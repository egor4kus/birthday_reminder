FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN mkdir -m 700 /data && chown 10001:10001 /data
COPY birthday_reminder/ ./birthday_reminder/
USER 10001:10001
CMD ["python", "-m", "birthday_reminder"]
