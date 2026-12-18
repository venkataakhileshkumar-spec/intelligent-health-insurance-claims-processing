# Intelligent Health Insurance Claims Processing

A simple command-line application built with Python 3 and SQLite (no external dependencies).

## How the "intelligence" works
Every submitted claim goes through an automatic pipeline:

1. **Validation** - policy active, claim date inside policy period, service covered by the plan, coverage limit not exhausted. Failures are rejected automatically.
2. **Fraud-risk scoring (0-100)** - rule-based red flags:
   - possible duplicate claim (+60)
   - claim is a large share of the coverage limit (+15 / +30)
   - many claims in the last 30 days (+10 / +25)
   - claim within 30 days of policy start (+20)
   - large round-number amount (+10)
3. **Decision**
   - risk score >= 60 -> **Manual Review**
   - otherwise **Approved** (after plan co-pay) or **Partially Approved** (capped by remaining limit)

A human reviewer can then approve or reject claims held in Manual Review.

## Plans
| Plan | Limit | Co-pay | Covered services |
|---|---|---|---|
| Basic | 5,000 | 30% | Consultation, Medication, Lab Test |
| Standard | 20,000 | 20% | + Hospitalization, Surgery |
| Premium | 50,000 | 10% | + Dental, Maternity |

Edit the `PLANS` dictionary and `RISK_REVIEW_THRESHOLD` in `claims_system.py` to change the rules.

## Run
```
python claims_system.py --demo   # sample data showing each type of decision
python claims_system.py          # interactive menu (creates claims.db)
```

## Ideas for extending
- Replace the rule-based scoring with a machine-learning model (e.g. scikit-learn)
- Add claim document uploads and OCR
- Add user roles (customer, adjuster, admin) and a web UI
- Handle real patient data only with proper security and HIPAA/GDPR compliance
