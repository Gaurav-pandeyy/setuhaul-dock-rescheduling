.PHONY: up down test test-nomodel proof eval demo
up:
	docker compose up --build -d
down:
	docker compose down
test: test-nomodel
test-nomodel:
	docker compose exec -T -e LLM_ENABLED=false -e SETUHAUL_TEST_LIVE=1 app python -m pytest -q
proof:
	python scripts/run_proofs.py
eval:
	docker compose exec -e LLM_ENABLED=false app python -m eval.run
demo:
	docker compose exec -T app python scripts/fake_telegram.py --demo
