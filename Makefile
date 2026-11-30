SHELL := /bin/bash
BASE ?= http://localhost
IDS ?= /tmp/haystack-photos/ids.txt

.PHONY: help test lint fmt photos seed bench smoke up-store up-front down logs bf

help: ## show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

test: ## run unit tests
	python3 -m pytest

lint: ## check formatting and imports
	python3 -m ruff check .

fmt: ## apply safe lint fixes
	python3 -m ruff check --fix .

photos: ## generate 500 test images in /tmp/haystack-photos
	python3 scripts/make_photos.py --count 500 --out /tmp/haystack-photos

seed: ## upload those images to $(BASE) and write ids.txt
	python3 scripts/seed.py --dir /tmp/haystack-photos --base $(BASE)

bench: ## 60s Zipf read workload at 32 connections
	python3 scripts/loadgen.py --ids $(IDS) --base $(BASE) --concurrency 32 --duration 60

smoke: ## 11-check contract test against $(BASE)
	./scripts/smoke-test.sh $(BASE)

up-store: ## start the object store node (run on Node B)
	cd node-b && docker compose up -d --build

up-front: ## start the front-end node (run on Node A)
	cd node-a && docker compose up -d --build

down: ## stop both stacks
	-cd node-b && docker compose down
	-cd node-a && docker compose down

logs: ## tail the front-end API log
	cd node-a && docker compose logs -f api

bf: ## differential test for the optional Brainfuck verifier
	python3 extras/brainfuck/fuzz.py --random 2000
