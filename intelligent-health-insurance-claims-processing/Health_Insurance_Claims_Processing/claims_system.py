"""
Intelligent Health Insurance Claims Processing
----------------------------------------------
A simple command-line application using Python and SQLite.

The "intelligent" part is a rule-based engine that automatically:
  1. Validates each claim (policy active? date in range? service covered?)
  2. Calculates a fraud-risk score from several red-flag rules
  3. Decides: APPROVED, PARTIALLY APPROVED, REJECTED or MANUAL REVIEW
  4. Applies co-pay and remaining coverage limit to the payout

Run:
    python claims_system.py          # interactive menu
    python claims_system.py --demo   # load sample data and process claims
"""

import sqlite3
import sys
from datetime import datetime, timedelta

DB_FILE = "claims.db"

# ----------------------------------------------------------------------
# Plan configuration (edit these to change business rules)
# ----------------------------------------------------------------------
PLANS = {
    "Basic": {
        "limit": 5000,
        "copay": 0.30,  # patient pays 30%
        "covered": {"Consultation", "Medication", "Lab Test"},
    },
    "Standard": {
        "limit": 20000,
        "copay": 0.20,
        "covered": {"Consultation", "Medication", "Lab Test", "Hospitalization", "Surgery"},
    },
    "Premium": {
        "limit": 50000,
        "copay": 0.10,
        "covered": {
            "Consultation", "Medication", "Lab Test", "Hospitalization",
            "Surgery", "Dental", "Maternity",
        },
    },
}

RISK_REVIEW_THRESHOLD = 60  # risk score at/above this goes to manual review
DATE_FMT = "%Y-%m-%d"


# ----------------------------------------------------------------------
# Database
# ----------------------------------------------------------------------
def get_connection(db_file=DB_FILE):
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS policies (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            holder_name   TEXT NOT NULL,
            plan          TEXT NOT NULL,
            coverage_limit REAL NOT NULL,
            used_amount   REAL NOT NULL DEFAULT 0,
            start_date    TEXT NOT NULL,
            end_date      TEXT NOT NULL,
            status        TEXT NOT NULL DEFAULT 'Active'
        );

        CREATE TABLE IF NOT EXISTS claims (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            policy_id       INTEGER NOT NULL REFERENCES policies(id) ON DELETE CASCADE,
            claim_date      TEXT NOT NULL,
            claim_type      TEXT NOT NULL,
            amount          REAL NOT NULL CHECK (amount > 0),
            description     TEXT,
            status          TEXT NOT NULL DEFAULT 'Submitted',
            risk_score      INTEGER NOT NULL DEFAULT 0,
            approved_amount REAL NOT NULL DEFAULT 0,
            decision_reason TEXT,
            created_at      TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.commit()


# ----------------------------------------------------------------------
# Policies
# ----------------------------------------------------------------------
def add_policy(conn, holder_name, plan, start_date, years=1):
    if plan not in PLANS:
        raise ValueError(f"Plan must be one of: {', '.join(PLANS)}")
    start = datetime.strptime(start_date, DATE_FMT)
    end = start + timedelta(days=365 * years)
    cur = conn.execute(
        """INSERT INTO policies (holder_name, plan, coverage_limit, start_date, end_date)
           VALUES (?, ?, ?, ?, ?)""",
        (holder_name, plan, PLANS[plan]["limit"],
         start.strftime(DATE_FMT), end.strftime(DATE_FMT)),
    )
    conn.commit()
    return cur.lastrowid


def get_policy(conn, policy_id):
    return conn.execute("SELECT * FROM policies WHERE id = ?", (policy_id,)).fetchone()


def list_policies(conn):
    return conn.execute("SELECT * FROM policies ORDER BY id").fetchall()


# ----------------------------------------------------------------------
# Intelligent engine
# ----------------------------------------------------------------------
def calculate_risk(conn, policy, claim_date, claim_type, amount, exclude_id=0):
    """Return (score 0-100, list of reasons). Higher = more suspicious.

    exclude_id is the claim being processed, so it is not compared with itself.
    """
    score, flags = 0, []

    # Rule 1: duplicate of an existing claim (same type, amount, date)
    dup = conn.execute(
        """SELECT 1 FROM claims
           WHERE policy_id = ? AND claim_type = ? AND amount = ? AND claim_date = ?
             AND status != 'Rejected' AND id != ?""",
        (policy["id"], claim_type, amount, claim_date, exclude_id),
    ).fetchone()
    if dup:
        score += 60
        flags.append("Possible duplicate claim")

    # Rule 2: unusually large compared with the policy limit
    ratio = amount / policy["coverage_limit"]
    if ratio >= 0.5:
        score += 30
        flags.append("Claim is 50%+ of total coverage limit")
    elif ratio >= 0.25:
        score += 15
        flags.append("Claim is 25%+ of total coverage limit")

    # Rule 3: many claims in the last 30 days (frequency)
    cdate = datetime.strptime(claim_date, DATE_FMT)
    since = (cdate - timedelta(days=30)).strftime(DATE_FMT)
    recent = conn.execute(
        """SELECT COUNT(*) FROM claims
           WHERE policy_id = ? AND claim_date >= ? AND claim_date <= ? AND id != ?""",
        (policy["id"], since, claim_date, exclude_id),
    ).fetchone()[0]
    if recent >= 3:
        score += 25
        flags.append(f"{recent} other claims in the last 30 days")
    elif recent == 2:
        score += 10
        flags.append("2 other claims in the last 30 days")

    # Rule 4: claim shortly after the policy started
    days_since_start = (cdate - datetime.strptime(policy["start_date"], DATE_FMT)).days
    if days_since_start < 30:
        score += 20
        flags.append("Claim within 30 days of policy start")

    # Rule 5: suspiciously round, high amount
    if amount >= 5000 and amount % 1000 == 0:
        score += 10
        flags.append("Large round-number amount")

    return min(score, 100), flags


def process_claim(conn, claim_id):
    """Run the full decision pipeline on a claim and save the result."""
    claim = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
    policy = get_policy(conn, claim["policy_id"])
    plan = PLANS[policy["plan"]]

    status, approved, reasons = None, 0.0, []

    # ---- Step 1: hard validation rules (automatic rejection) ----
    cdate = datetime.strptime(claim["claim_date"], DATE_FMT)
    if policy["status"] != "Active":
        status, reasons = "Rejected", ["Policy is not active"]
    elif not (datetime.strptime(policy["start_date"], DATE_FMT) <= cdate
              <= datetime.strptime(policy["end_date"], DATE_FMT)):
        status, reasons = "Rejected", ["Claim date is outside the policy period"]
    elif claim["claim_type"] not in plan["covered"]:
        status = "Rejected"
        reasons = [f"'{claim['claim_type']}' is not covered under the {policy['plan']} plan"]
    elif policy["used_amount"] >= policy["coverage_limit"]:
        status, reasons = "Rejected", ["Coverage limit has been exhausted"]

    # ---- Step 2: fraud / risk scoring ----
    score, flags = calculate_risk(
        conn, policy, claim["claim_date"], claim["claim_type"], claim["amount"],
        exclude_id=claim_id,
    )
    reasons.extend(flags)

    # ---- Step 3: decision ----
    if status is None:
        if score >= RISK_REVIEW_THRESHOLD:
            status = "Manual Review"
            reasons.insert(0, f"High risk score ({score}) - needs human review")
        else:
            payable = claim["amount"] * (1 - plan["copay"])
            remaining = policy["coverage_limit"] - policy["used_amount"]
            if payable > remaining:
                approved, status = remaining, "Partially Approved"
                reasons.insert(0, "Payout capped at remaining coverage limit")
            else:
                approved, status = payable, "Approved"
                reasons.insert(0, f"Approved after {int(plan['copay'] * 100)}% co-pay")
            conn.execute(
                "UPDATE policies SET used_amount = used_amount + ? WHERE id = ?",
                (approved, policy["id"]),
            )

    conn.execute(
        """UPDATE claims SET status = ?, risk_score = ?, approved_amount = ?,
           decision_reason = ? WHERE id = ?""",
        (status, score, round(approved, 2), "; ".join(reasons), claim_id),
    )
    conn.commit()
    return conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()


def submit_claim(conn, policy_id, claim_date, claim_type, amount, description=""):
    if not get_policy(conn, policy_id):
        raise ValueError("Policy not found.")
    datetime.strptime(claim_date, DATE_FMT)
    if amount <= 0:
        raise ValueError("Amount must be greater than zero.")
    cur = conn.execute(
        """INSERT INTO claims (policy_id, claim_date, claim_type, amount, description)
           VALUES (?, ?, ?, ?, ?)""",
        (policy_id, claim_date, claim_type, amount, description),
    )
    conn.commit()
    return process_claim(conn, cur.lastrowid)


def review_claim(conn, claim_id, approve):
    """Human decision for a claim held in Manual Review."""
    claim = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
    if not claim:
        raise ValueError("Claim not found.")
    if claim["status"] != "Manual Review":
        raise ValueError("Only claims in 'Manual Review' can be decided manually.")
    policy = get_policy(conn, claim["policy_id"])
    if approve:
        payable = claim["amount"] * (1 - PLANS[policy["plan"]]["copay"])
        payable = min(payable, policy["coverage_limit"] - policy["used_amount"])
        conn.execute("UPDATE policies SET used_amount = used_amount + ? WHERE id = ?",
                     (payable, policy["id"]))
        conn.execute(
            """UPDATE claims SET status='Approved', approved_amount=?,
               decision_reason = decision_reason || '; Approved by reviewer' WHERE id=?""",
            (round(payable, 2), claim_id),
        )
    else:
        conn.execute(
            """UPDATE claims SET status='Rejected', approved_amount=0,
               decision_reason = decision_reason || '; Rejected by reviewer' WHERE id=?""",
            (claim_id,),
        )
    conn.commit()


# ----------------------------------------------------------------------
# Reports
# ----------------------------------------------------------------------
def list_claims(conn, status=None):
    query = """SELECT c.id, p.holder_name AS holder, c.claim_date AS date,
                      c.claim_type AS type, c.amount, c.status, c.risk_score AS risk,
                      c.approved_amount AS payout, c.decision_reason AS reason
               FROM claims c JOIN policies p ON p.id = c.policy_id"""
    params = ()
    if status:
        query += " WHERE c.status = ?"
        params = (status,)
    return conn.execute(query + " ORDER BY c.id", params).fetchall()


def summary(conn):
    return conn.execute(
        """SELECT status, COUNT(*) AS claims, ROUND(SUM(amount), 2) AS claimed,
                  ROUND(SUM(approved_amount), 2) AS paid_out
           FROM claims GROUP BY status ORDER BY status"""
    ).fetchall()


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def print_rows(rows, title):
    print(f"\n--- {title} ---")
    if not rows:
        print("  (nothing found)")
        return
    for row in rows:
        print("  " + " | ".join(f"{k}: {row[k]}" for k in row.keys()))


def print_decision(claim):
    print(f"\nClaim #{claim['id']} -> {claim['status'].upper()}")
    print(f"  Risk score : {claim['risk_score']}/100")
    print(f"  Payout     : {claim['approved_amount']}")
    print(f"  Reasons    : {claim['decision_reason']}")


def ask(prompt):
    while True:
        value = input(prompt).strip()
        if value:
            return value
        print("  This field is required.")


def ask_number(prompt, cast=float):
    while True:
        try:
            return cast(input(prompt).strip())
        except ValueError:
            print("  Please enter a valid number.")


MENU = """
==== Intelligent Health Insurance Claims Processing ====
 1. Create policy              5. List claims by status
 2. List policies              6. Manual review decision
 3. Submit a claim             7. Summary report
 4. List all claims            0. Exit
"""


def run_cli():
    conn = get_connection()
    init_db(conn)
    while True:
        print(MENU)
        choice = input("Choose an option: ").strip()
        try:
            if choice == "1":
                pid = add_policy(
                    conn, ask("Holder name: "),
                    ask(f"Plan ({'/'.join(PLANS)}): ").title(),
                    ask("Start date (YYYY-MM-DD): "),
                )
                print(f"Policy created with ID {pid}.")
            elif choice == "2":
                print_rows(list_policies(conn), "Policies")
            elif choice == "3":
                claim = submit_claim(
                    conn,
                    ask_number("Policy ID: ", int),
                    ask("Claim date (YYYY-MM-DD): "),
                    ask("Claim type (e.g. Consultation, Surgery, Dental): ").title(),
                    ask_number("Amount: "),
                    input("Description: ").strip(),
                )
                print_decision(claim)
            elif choice == "4":
                print_rows(list_claims(conn), "All claims")
            elif choice == "5":
                print_rows(list_claims(conn, ask("Status: ").title()), "Claims")
            elif choice == "6":
                print_rows(list_claims(conn, "Manual Review"), "Awaiting review")
                cid = ask_number("Claim ID to decide (0 to cancel): ", int)
                if cid:
                    approve = ask("Approve? (y/n): ").lower().startswith("y")
                    review_claim(conn, cid, approve)
                    print("Decision saved.")
            elif choice == "7":
                print_rows(summary(conn), "Summary")
            elif choice == "0":
                print("Goodbye!")
                break
            else:
                print("Invalid option.")
        except ValueError as err:
            print(f"Error: {err}")
        except sqlite3.Error as err:
            print(f"Database error: {err}")
    conn.close()


def run_demo():
    """Load sample data so you can see every kind of decision."""
    conn = get_connection(":memory:")
    init_db(conn)
    basic = add_policy(conn, "Alice Johnson", "Basic", "2026-01-01")
    prem = add_policy(conn, "Bob Martin", "Premium", "2026-06-01")

    samples = [
        (basic, "2026-03-10", "Consultation", 200, "Routine visit"),
        (basic, "2026-03-10", "Consultation", 200, "Same visit submitted twice"),
        (basic, "2026-04-02", "Dental", 400, "Dental not covered in Basic"),
        (basic, "2026-05-15", "Lab Test", 1000, "Blood panel"),
        (prem, "2026-06-10", "Surgery", 30000, "Early, large, round claim"),
        (prem, "2026-09-20", "Hospitalization", 8000, "3-day stay"),
    ]
    for pol, date, ctype, amt, desc in samples:
        print_decision(submit_claim(conn, pol, date, ctype, amt, desc))
    print_rows(summary(conn), "Summary")
    conn.close()


if __name__ == "__main__":
    if "--demo" in sys.argv:
        run_demo()
    else:
        run_cli()
