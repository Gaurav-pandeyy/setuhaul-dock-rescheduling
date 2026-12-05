"""Synthetic Telegram webhook simulator; no real Telegram credentials are used."""
import argparse, json, os
import time
from uuid import uuid4
import httpx

def update(update_id=99001, chat_id=900000000006, text="SHP1006 late by 45 minutes"):
    return {"update_id":update_id,"message":{"message_id":update_id,"date":1785825000,
        "chat":{"id":chat_id,"type":"private"},"text":text}}


def wait_for_reply(client, webhook, update_id):
    outbox = webhook.rsplit("/", 1)[0] + f"/fake/outbox/{update_id}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(outbox)
        if response.status_code != 404:
            response.raise_for_status()
            message = response.json()
            if message["status"] == "SENT":
                return message
        time.sleep(0.1)
    raise TimeoutError(f"No recorded reply for update {update_id}")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--url",default="http://localhost:8000/telegram/webhook")
    secret=os.getenv("TELEGRAM_WEBHOOK_SECRET")
    if not secret and __import__("pathlib").Path(".env").exists():
        for line in __import__("pathlib").Path(".env").read_text().splitlines():
            if line.startswith("TELEGRAM_WEBHOOK_SECRET="): secret=line.split("=",1)[1]
    parser.add_argument("--secret",default=secret or "local-webhook-secret")
    parser.add_argument("--demo",action="store_true")
    args=parser.parse_args()
    first_id = uuid4().int % 10**12
    samples=[update(first_id,900000000006,"SHP1006 I am late by 45 minutes"),
             update(first_id+1,900000000013,"SHP1013 slot options batao"),
             update(first_id+2,900000000004,"I am late by one hour"),
             update(first_id+3,999999999999,"Hello dispatch")]
    if not args.demo: samples=samples[:1]
    with httpx.Client(timeout=10) as client:
        for sample in samples:
            response=client.post(args.url,headers={"X-Telegram-Bot-Api-Secret-Token":args.secret},json=sample)
            response.raise_for_status()
            print(response.status_code,json.dumps(response.json(),ensure_ascii=False))
            print("reply",json.dumps(wait_for_reply(client,args.url,sample["update_id"]),ensure_ascii=False))

if __name__=="__main__":main()
