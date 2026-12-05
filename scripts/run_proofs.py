"""Run application proofs, then the direct-overlap SQL as postgres inside the DB container."""
import json
import shutil
import subprocess
from pathlib import Path


ROOT=Path(__file__).resolve().parents[1]
RESULT=ROOT/"proofs"/"results"
RESULT.mkdir(exist_ok=True)


def run(command,**kwargs):
    return subprocess.run(command,cwd=ROOT,capture_output=True,text=True,**kwargs)


def main():
    docker=shutil.which("docker")
    report={"application":"NOT RUN","direct_overlap":"NOT RUN"}
    if not docker:
        report["application"]="NOT RUN (Docker CLI unavailable)"
        report["direct_overlap"]="NOT RUN (Docker CLI unavailable)"
    else:
        app_result=RESULT/"proofs.json"
        app_result.unlink(missing_ok=True)
        app=run([docker,"compose","exec","-T","-e","LLM_ENABLED=false","-e","SETUHAUL_TEST_LIVE=1",
                 "app","python","proofs/run.py"])
        if app_result.exists():
            try: report=json.loads(app_result.read_text(encoding="utf-8"))
            except Exception: report={"application":app.stdout.strip()}
        else:
            report={"database":"NOT RUN (app command produced no proof report)"}
        report["application_run"]={"exit_code":app.returncode,"stdout":app.stdout.strip(),"stderr":app.stderr.strip()}
        if str(report.get("database","")).startswith("NOT RUN"):
            report["application"]="NOT RUN (database or app unavailable)"
        elif app.returncode!=0:
            report["application"]="FAILED (see application_run)"
        elif all(isinstance(report.get(name),dict) and report[name].get("pass")
                 for name in ("concurrency","break_suite")):
            report["application"]="PASS"
        else:
            report["application"]="FAILED (a required application proof did not pass)"
        sql=run([docker,"compose","exec","-T","db","psql","-X","-v","ON_ERROR_STOP=1",
                 "-U","setuhaul","-d","setuhaul"],input=(ROOT/"proofs"/"direct_overlap.sql").read_text(encoding="utf-8"))
        output=(sql.stdout+"\n"+sql.stderr).strip()
        report["direct_overlap"]={"exit_code":sql.returncode,"stdout":sql.stdout.strip(),
                                 "stderr":sql.stderr.strip(),"pass":sql.returncode==0 and "PASS: superuser direct insert was rejected" in output}
        if sql.returncode!=0:
            report["direct_overlap"]["pass"]=False
    (RESULT/"proofs.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    (RESULT/"proofs.md").write_text("# Proof results\n\n```json\n"+json.dumps(report,indent=2)+"\n```\n",encoding="utf-8")
    print(json.dumps(report,indent=2))
    if report.get("application") not in {"PASS"}:
        raise SystemExit(1)
    if isinstance(report.get("direct_overlap"),dict) and not report["direct_overlap"].get("pass"):
        raise SystemExit(1)


if __name__=="__main__":main()
