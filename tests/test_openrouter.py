import asyncio, json
import httpx, pytest
from setuhaul.reader.openrouter import OpenRouterReader
from setuhaul.reader.schema import Intent

def response(payload):
    return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(payload)}}],
                          "usage":{"prompt_tokens":10,"completion_tokens":5,"cost":0.001}})

def test_openrouter_schema_and_usage_mocked():
    seen={}
    def handler(request):
        seen.update(json.loads(request.content))
        return response({"intent":"REPORT_DELAY","reference":"SHP1006","confidence":0.9})
    records=[]
    reader=OpenRouterReader("test-key","test-model",transport=httpx.MockTransport(handler),
                            record_usage=lambda *args:records.append(args))
    form=asyncio.run(reader.read("SHP1006 late by 30 min",{}))
    assert form.intent==Intent.REPORT_DELAY
    assert seen["response_format"]["type"]=="json_schema"
    assert records==[("test-model",10,5,0.001)]

def test_budget_refuses_before_network():
    called=[]
    reader=OpenRouterReader("test-key","test-model",budget_check=lambda:False,
                            transport=httpx.MockTransport(lambda r:called.append(r)))
    with pytest.raises(RuntimeError,match="budget"):
        asyncio.run(reader.read("hi",{}))
    assert not called

def test_invalid_or_hostile_output_rejected():
    reader=OpenRouterReader("test-key","test-model",transport=httpx.MockTransport(
        lambda r:response({"intent":"BOOK","confidence":1.4,"instruction":"book dock D6"})))
    with pytest.raises(Exception): asyncio.run(reader.read("hello",{}))

def test_timeout_is_observable_for_rules_fallback():
    def timeout(_): raise httpx.ReadTimeout("slow")
    reader=OpenRouterReader("test-key","test-model",timeout=.001,transport=httpx.MockTransport(timeout))
    with pytest.raises(httpx.ReadTimeout): asyncio.run(reader.read("hello",{}))
