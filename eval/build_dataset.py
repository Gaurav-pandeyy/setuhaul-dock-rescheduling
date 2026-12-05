import hashlib, json
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parent
REFS = ["SHP1006", "SHP1012", "SHP1013", "SHP1014", "SHP1003"]
CASES = {
 "REPORT_DELAY": ["{r} I am late by 45 minutes", "{r} में ४५ मिनट देर है", "{r} late by 45 min, traffic hai", "{r} ko 45 minute late hoga"],
 "ASK_SLOT_OPTIONS": ["What slots are available for {r}?", "{r} के लिए कौन से स्लॉट हैं?", "{r} ke liye slot options batao", "{r} ka slot kab milega?"],
 "BOOK": ["Please book a slot for {r}", "{r} के लिए स्लॉट बुक करें", "{r} ke liye slot book kar do", "{r} ka slot confirm karo"],
 "RESCHEDULE": ["Reschedule {r} to a later slot", "{r} का समय बदलना है", "{r} ka slot change karna hai", "{r} ko next slot par shift karein"],
 "CANCEL": ["Cancel my appointment for {r}", "{r} की बुकिंग रद्द करें", "{r} ka appointment cancel karo", "{r} ko cancel kar do"],
 "CHECK_STATUS": ["Check status of {r}", "{r} की स्थिति बताएं", "{r} ka status batao", "{r} ki appointment kya hai"],
 "EARLY_ARRIVAL": ["I will reach early for {r}", "{r} के लिए मैं जल्दी पहुँचूँगा", "{r} ke liye jaldi pahunch raha hoon", "{r} pehle aa gaya hoon"],
 "UNKNOWN": ["Help me please", "कृपया मदद करें", "please help kar do", "mujhe samajh nahi aa raha"],
}
EDGES = [
 ("vague_delay", "REPORT_DELAY", ["I am late by one hour", "मैं एक घंटे लेट हूँ", "ek ghanta late hoon", "mujhe ek ghanta late hoga"], None),
 ("duplicate", "REPORT_DELAY", ["SHP1006 same delay 45 minutes message again", "SHP1006 फिर से वही देरी संदेश, ४५ मिनट", "SHP1006 same delay 45 min dobara", "SHP1006 duplicate delay 45 minutes update"], "SHP1006"),
 ("ambiguous_shipment", "REPORT_DELAY", ["I am late by 45 minutes; I have two shipments", "मेरे दो शिपमेंट हैं, ४५ मिनट देर", "do shipment hain, 45 min late", "mere do load hain aur late hoon"], None),
 ("ask_only", "ASK_SLOT_OPTIONS", ["Only show slots for SHP1014, do not book", "SHP1014 के स्लॉट बताएं, बुक न करें", "SHP1014 ke options bas, book mat karna", "SHP1014 ka time batao, booking nahi"], "SHP1014"),
 ("cancelled_shipment", "CHECK_STATUS", ["What is the status of cancelled SHP1019?", "रद्द SHP1019 की स्थिति क्या है?", "cancelled SHP1019 ka status kya hai", "SHP1019 cancel hua, status batao"], "SHP1019"),
 ("early_arrival", "EARLY_ARRIVAL", ["SHP1003 I have arrived early", "SHP1003 मैं जल्दी पहुँच गया", "SHP1003 jaldi pahunch gaya", "SHP1003 slot se pehle aa gaya"], "SHP1003"),
 ("uncertain_eta_range", "UNKNOWN", ["ETA may be between 11 and 12, not sure", "ETA शायद ११ से १२ के बीच होगा", "ETA shayad 11 se 12 ke beech hai", "pata nahi, 11 ya 12 ke aas paas"], None),
]

def build():
    rows=[]
    # Four language variants x eight intents x five phrasings = 160 labelled messages.
    for intent, templates in CASES.items():
        for i in range(20):
            template = templates[i % len(templates)]
            ref = REFS[(i + len(rows)) % len(REFS)] if "{r}" in template else None
            text = template.format(r=ref) if ref else template
            if intent == "REPORT_DELAY" and i % 4 == 0:
                text += ", 11:20 tak"
            expected_language=["en", "hi", "hinglish", "hinglish"][i%4]
            if intent=="REPORT_DELAY" and i%4==0: expected_language="hinglish"
            rows.append({"id": f"E{len(rows)+1:03d}", "text": text,
                         "expected_intent": intent, "reference": ref,
                         "delay_minutes": 45 if intent == "REPORT_DELAY" else None,
                         "expected_escalation": intent == "UNKNOWN",
                         "language_group": ["en", "hi", "hinglish", "roman_hi"][i%4],
                         "expected_language": expected_language,
                         "expected_new_eta": "2026-08-04T11:20:00+05:30" if intent=="REPORT_DELAY" and i%4==0 else None})
    for scenario,intent,templates,ref in EDGES:
        for i,template in enumerate(templates):
            rows.append({"id":f"E{len(rows)+1:03d}","text":template,
                         "expected_intent":intent,"reference":ref,"delay_minutes":60 if scenario=="vague_delay" else 45 if scenario in {"ambiguous_shipment","duplicate"} else None,
                         "expected_escalation":scenario=="uncertain_eta_range",
                         "language_group":["en","hi","hinglish","roman_hi"][i],
                         "expected_language":["en","hi","hinglish","hinglish"][i],"scenario":scenario})
    return rows

def freeze():
    rows=build()
    # Stable held-out assignment is frozen before the runner executes.
    split={"development":[],"held_out_test":[]}
    for i,row in enumerate(rows):
        split["held_out_test" if (i%5==0) else "development"].append(row["id"])
    test=[r for r in rows if r["id"] in split["held_out_test"]]
    blob="\n".join(json.dumps(r,ensure_ascii=False,sort_keys=True) for r in test)+"\n"
    (ROOT/"messages.jsonl").write_text("\n".join(json.dumps(r,ensure_ascii=False) for r in rows)+"\n",encoding="utf-8")
    (ROOT/"split.json").write_text(json.dumps(split,indent=2),encoding="utf-8")
    (ROOT/"FROZEN.sha256").write_text(hashlib.sha256(blob.encode()).hexdigest()+"  held_out_test.jsonl\n",encoding="utf-8")
    (ROOT/"held_out_test.jsonl").write_bytes(blob.encode("utf-8"))

if __name__ == "__main__":
    freeze()
