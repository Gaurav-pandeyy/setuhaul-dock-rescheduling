import asyncio, hashlib, json, os
from pathlib import Path
from collections import Counter, defaultdict
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from setuhaul.config import settings
from setuhaul.reader.rules import RulesReader
from setuhaul.reader.openrouter import OpenRouterReader
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parent

def load_test():
    expected=(ROOT/"FROZEN.sha256").read_text().split()[0]
    raw=(ROOT/"held_out_test.jsonl").read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected:
        raise SystemExit("held-out evaluation hash mismatch")
    return [json.loads(line) for line in raw.decode().splitlines()]

def metrics(results):
    total=len(results); correct=sum(x["pred_intent"]==x["expected_intent"] for x in results)
    escalation=sum(x["pred_escalation"]==x["expected_escalation"] for x in results)
    labels=sorted({x["expected_intent"] for x in results}|{x["pred_intent"] for x in results})
    matrix={a:{b:sum(x["expected_intent"]==a and x["pred_intent"]==b for x in results) for b in labels} for a in labels}
    return {"intent_accuracy":correct/total if total else None,
            "field_accuracy":{"reference":sum(x.get("pred_reference")==x.get("reference") for x in results)/total if total else None,
                              "delay_minutes":sum(x.get("pred_delay")==x.get("delay_minutes") for x in results)/total if total else None,
                              "language":sum(x.get("pred_language")==x.get("expected_language") for x in results)/total if total else None,
                              "new_eta":sum(x.get("pred_new_eta")==x.get("expected_new_eta") for x in results if x.get("expected_new_eta") is not None)/sum(x.get("expected_new_eta") is not None for x in results) if any(x.get("expected_new_eta") is not None for x in results) else None},
            "escalation_correctness":escalation/total if total else None,"confusion_matrix":matrix,"n":total}

async def main():
    rows=load_test(); rules=RulesReader(); result=[]
    for row in rows:
        now=datetime.fromisoformat("2026-08-04T10:00:00+05:30")
        form=await rules.read(row["text"],{"now":now})
        result.append({**row,"pred_intent":form.intent.value,"pred_reference":form.reference,
                       "pred_delay":form.delay_minutes,"pred_language":form.language.value,
                       "pred_new_eta":form.new_eta.isoformat() if form.new_eta else None,
                       "pred_escalation":form.intent.value=="UNKNOWN"})
    report={"rules_reader":metrics(result),"model_reader":"NOT RUN"}
    if settings.llm_enabled and settings.openrouter_api_key:
        model=OpenRouterReader(settings.openrouter_api_key,settings.openrouter_model,settings.llm_timeout_seconds)
        model_results=[]
        for row in rows:
            try:
                form=await model.read(row["text"],{})
                model_results.append({**row,"pred_intent":form.intent.value,"pred_reference":form.reference,
                    "pred_delay":form.delay_minutes,"pred_language":form.language.value,
                    "pred_new_eta":form.new_eta.isoformat() if form.new_eta else None,
                    "pred_escalation":form.intent.value=="UNKNOWN"})
            except Exception:
                model_results.append({**row,"pred_intent":"UNKNOWN","pred_reference":None,
                    "pred_delay":None,"pred_language":"en","pred_new_eta":None,"pred_escalation":True})
        report["model_reader"]=metrics(model_results)
    (ROOT/"EVAL_REPORT.md").write_text("# Evaluation report\n\n"+json.dumps(report,indent=2,ensure_ascii=False)+
        "\n\nDataset is synthetic and templated by the same author as the rules. The rules existed before the held-out split was generated, so the hash protects future edits but this is not an independent blind test. The reported scores are optimistic and are not evidence of field performance. Model evaluation is NOT RUN without an API key.\n",encoding="utf-8")
    print(json.dumps(report,indent=2))

if __name__=="__main__": asyncio.run(main())
