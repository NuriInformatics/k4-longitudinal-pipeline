COMPOSE = podman compose -p longitudinal-manual
WORKER = $(COMPOSE) run --rm -T --no-deps worker
SMOKE_REPO = honojs/hono

export INSTALL_PIPELINE

.PHONY: help up smoke
help:
	@printf '%s\n' 'make up                         Bangun dan jalankan stack.' \
		'make up INSTALL_PIPELINE=true   Pasang pipeline ke PATH sebelum Compose.' \
		'make smoke                      Uji GitHub di proyek Compose terpisah.'

up:
	@set -eu; \
	install_cli="$${INSTALL_PIPELINE-}"; \
	if [ -z "$$install_cli" ] && [ -f .env ]; then \
		install_cli=$$(sed -n 's/^INSTALL_PIPELINE=//p' .env); \
	fi; \
	case "$${install_cli:-false}" in \
		false) ;; \
		true) \
			bin="$$HOME/.local/bin"; \
			launcher="$$(pwd -P)/pipeline"; \
			case ":$$PATH:" in \
				*":$$bin:"*) ;; \
				*) printf 'Tambahkan %s ke PATH, lalu ulangi.\n' "$$bin" >&2; exit 1 ;; \
			esac; \
			existing=$$(command -v pipeline || true); \
			if [ -n "$$existing" ] && [ "$$existing" != "$$bin/pipeline" ]; then \
				printf 'Command pipeline sudah ada di PATH: %s\n' "$$existing" >&2; exit 1; \
			fi; \
			mkdir -p "$$bin"; \
			if [ ! -L "$$bin/pipeline" ] || [ "$$(readlink "$$bin/pipeline")" != "$$launcher" ]; then \
				ln -sT -- "$$launcher" "$$bin/pipeline"; \
			fi ;; \
		*) printf '%s\n' 'INSTALL_PIPELINE harus true atau false.' >&2; exit 1 ;; \
	esac
	podman compose up -d --build

smoke:
	$(COMPOSE) build worker
	$(WORKER) validate
	$(COMPOSE) up -d --wait --wait-timeout 90 db
	$(WORKER) migrate
	$(WORKER) add --repo $(SMOKE_REPO)
	@set -eu; \
	result=$$($(WORKER) initial --repo $(SMOKE_REPO) --page-size 5 --max-pages 1); \
	printf '%s\n' "$$result"; \
	run_id=$$(printf '%s\n' "$$result" | python3 -I -c 'import json, sys; run = json.load(sys.stdin); print(run["id"] if run["status"] == "paused" else "")'); \
	if [ -n "$$run_id" ]; then \
		$(WORKER) resume --run-id "$$run_id" --max-pages 1; \
	fi
