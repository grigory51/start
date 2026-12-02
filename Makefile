.PHONY: up ai ai\:claude ai\:codex ai\:kimi files manage seed settings lint format

# Флаги для start пробрасываются после `--`, напр.:
#   make up -- --force
#   make ai:claude -- --dry-run
# Всё, что не имя цели, попадает в ARGS и уходит в команду; лишние goals гасятся
# no-op правилом ниже, чтобы make не ругался «No rule to make target».
ARGS := $(filter-out up ai ai:claude ai:codex ai:kimi files manage seed settings lint format,$(MAKECMDGOALS))

# START — обёртка запуска CLI: сама выбирает uv, а без него поднимает локальный .venv
# (см. scripts/run.sh). Чтобы `make …` работал и на машинах без uv (напр. Debian-нетбук).
START := ./scripts/run.sh

lint:
	uv run ruff check cli tests scripts
	uv run ruff format --check cli tests scripts

format:
	uv run ruff check --fix cli tests scripts
	uv run ruff format cli tests scripts

# up — полная синхронизация обоих доменов: Claude + Files.
up:
	$(START) up $(ARGS)

ai:
	$(START) up --only ai $(ARGS)

# ai:claude — только Claude backend.
ai\:claude:
	$(START) up --only ai:claude $(ARGS)

# ai:codex — только Codex backend.
ai\:codex:
	$(START) up --only ai:codex $(ARGS)

ai\:kimi:
	$(START) up --only ai:kimi $(ARGS)

# files — только домен Files ($HOME): симлинки [[dotfiles]] (без сабмодулей/seed/settings).
files:
	$(START) up --only files $(ARGS)

# manage — TUI: просмотр агентов/плагинов, включение/выключение скилов.
manage:
	$(START) $(ARGS)

# seed — пересобрать plugin seed (.seed/) + merge settings.
seed:
	$(START) seed $(ARGS)

# settings — показать diff managed-ключей settings.json (без записи).
settings:
	$(START) settings --dry-run $(ARGS)

# Проглотить проброшенные флаги (goals после `--`), чтобы make не искал под них цель.
ifneq ($(ARGS),)
$(ARGS):
	@:
endif
