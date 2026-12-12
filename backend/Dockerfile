FROM python:3.12-slim
WORKDIR /srv/app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# 持久卷挂载点：命名卷 workbench-data 挂到这里，SQLite 与节点身份都写在卷内。
RUN mkdir -p /srv/data
ENV WORKBENCH_DB=/srv/data/workbench.sqlite3
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
