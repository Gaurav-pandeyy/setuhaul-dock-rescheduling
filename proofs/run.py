import os, json, subprocess, sys
from pathlib import Path
from urllib.parse import urlparse
from psycopg import connect

ROOT=Path(__file__).resolve().parent
RESULT=ROOT/"results"
RESULT.mkdir(exist_ok=True)

def main():
    url=os.getenv("DATABASE_URL","postgresql://setuhaul:setuhaul@localhost:5432/setuhaul")
    if urlparse(url).hostname not in {"localhost","127.0.0.1","::1","db","postgres"}:
        raise SystemExit("Proofs refused: DATABASE_URL must be local or Compose db")
    try:
        with connect(url,connect_timeout=2) as c: c.execute("select 1")
    except Exception as exc:
        report={"database":f"NOT RUN ({type(exc).__name__}: {exc})","concurrency":"NOT RUN",
                "direct_overlap":"NOT RUN","break_suite":"NOT RUN (database unavailable)"}
    else:
        report={"database":"connected","direct_overlap":"NOT RUN (requires superuser SQL step in scripts/run_proofs.py)"}
        for name,script in (("concurrency","concurrency.py"),):
            run=subprocess.run([sys.executable,str(ROOT/script)],capture_output=True,text=True,env=os.environ.copy())
            report[name]={"exit_code":run.returncode,"stdout":run.stdout.strip(),"stderr":run.stderr.strip(),
                          "pass":run.returncode==0}
        tests=subprocess.run([sys.executable,"-m","pytest","-q"],capture_output=True,text=True,
                             cwd=ROOT.parent,env=os.environ.copy())
        report["break_suite"]={"exit_code":tests.returncode,"stdout":tests.stdout.strip(),
                               "stderr":tests.stderr.strip(),"pass":tests.returncode==0}
    (RESULT/"proofs.json").write_text(json.dumps(report,indent=2))
    (RESULT/"proofs.md").write_text("# Proof results\n\n```json\n"+json.dumps(report,indent=2)+"\n```\n")
    print(json.dumps(report,indent=2))
    if str(report.get("database","")).startswith("NOT RUN"):
        raise SystemExit(2)
    failed=[]
    for name in ("concurrency","break_suite"):
        outcome=report.get(name)
        if not isinstance(outcome,dict) or not outcome.get("pass"):
            failed.append(name)
    if failed:
        raise SystemExit(1)

if __name__=="__main__":main()
