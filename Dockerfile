FROM node:26-bookworm-slim AS node
FROM python:3.12-slim-bookworm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates libgomp1 libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/* && node --version
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd -m -u 10001 clip && mkdir /models && chown clip:clip /models
COPY server.py audio.py ./
COPY static ./static
USER clip
ENV MODEL_DIR=/models SIDON_BACKEND=onnx PYTHONDONTWRITEBYTECODE=1 PORT=8000
EXPOSE 8000
CMD ["sh","-c","exec uvicorn server:app --host 0.0.0.0 --port \"$PORT\" --no-access-log"]
