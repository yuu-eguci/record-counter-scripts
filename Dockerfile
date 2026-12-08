FROM python:3.14-slim

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY . .

# 同梱のサンプル DB を作り、レコード数を数えます。
CMD ["sh", "-c", "python make_sample_db.py /tmp/sample.sqlite3 && python CountSqlite.py /tmp/sample.sqlite3"]
