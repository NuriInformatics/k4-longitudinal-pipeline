COMPOSE = podman compose -p longitudinal-manual
WORKER = $(COMPOSE) run --rm -T --no-deps worker

.PHONY: help smoke
help:
	@printf '%s\n' 'make smoke  Uji GitHub dan PostgreSQL di proyek Compose terpisah.'

smoke:
	$(COMPOSE) build worker
	$(WORKER) validate
	$(COMPOSE) up -d --wait --wait-timeout 90 db
	$(WORKER) migrate
	@set -eu; \
	result=$$($(WORKER) initial --repo honojs/hono --page-size 5 --max-pages 1); \
	printf '%s\n' "$$result"; \
	run_id=$$(printf '%s\n' "$$result" | python3 -I -c 'import json, sys; run = json.load(sys.stdin); print(run["id"] if run["status"] == "paused" else "")'); \
	if [ -n "$$run_id" ]; then \
		$(WORKER) resume --run-id "$$run_id" --max-pages 1; \
	fi
