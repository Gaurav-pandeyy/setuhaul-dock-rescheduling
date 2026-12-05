# Evaluation report

{
  "rules_reader": {
    "intent_accuracy": 1.0,
    "field_accuracy": {
      "reference": 1.0,
      "delay_minutes": 1.0,
      "language": 1.0,
      "new_eta": 1.0
    },
    "escalation_correctness": 1.0,
    "confusion_matrix": {
      "ASK_SLOT_OPTIONS": {
        "ASK_SLOT_OPTIONS": 5,
        "BOOK": 0,
        "CANCEL": 0,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 0,
        "UNKNOWN": 0
      },
      "BOOK": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 4,
        "CANCEL": 0,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 0,
        "UNKNOWN": 0
      },
      "CANCEL": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 0,
        "CANCEL": 4,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 0,
        "UNKNOWN": 0
      },
      "CHECK_STATUS": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 0,
        "CANCEL": 0,
        "CHECK_STATUS": 4,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 0,
        "UNKNOWN": 0
      },
      "EARLY_ARRIVAL": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 0,
        "CANCEL": 0,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 5,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 0,
        "UNKNOWN": 0
      },
      "REPORT_DELAY": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 0,
        "CANCEL": 0,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 7,
        "RESCHEDULE": 0,
        "UNKNOWN": 0
      },
      "RESCHEDULE": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 0,
        "CANCEL": 0,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 4,
        "UNKNOWN": 0
      },
      "UNKNOWN": {
        "ASK_SLOT_OPTIONS": 0,
        "BOOK": 0,
        "CANCEL": 0,
        "CHECK_STATUS": 0,
        "EARLY_ARRIVAL": 0,
        "REPORT_DELAY": 0,
        "RESCHEDULE": 0,
        "UNKNOWN": 5
      }
    },
    "n": 38
  },
  "model_reader": "NOT RUN"
}

Dataset is synthetic and templated by the same author as the rules. The rules existed before the held-out split was generated, so the hash protects future edits but this is not an independent blind test. The reported scores are optimistic and are not evidence of field performance. Model evaluation is NOT RUN without an API key.
