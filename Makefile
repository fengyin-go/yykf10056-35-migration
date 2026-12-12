.PHONY: install backend frontend cutover-demo migrate

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

# 滚动切换端到端演练：自包含启动两个实例，验证持久卷、单写入者、排队、接管与原编号恢复。
cutover-demo:
	cd backend && .venv/bin/python -I scripts/rolling_cutover_demo.py

# 把旧容器/旧路径里的 SQLite 迁到持久卷（SOURCE/TARGET 按需覆盖）。
migrate:
	cd backend && .venv/bin/python -I scripts/migrate_sqlite_volume.py \
		--source "$(SOURCE)" --target "$(TARGET)"
