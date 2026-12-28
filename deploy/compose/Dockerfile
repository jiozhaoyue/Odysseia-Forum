FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY src ./src
COPY config ./config
COPY contracts ./contracts

RUN pip install --no-cache-dir ".[postgres,redis,discord,tokenizer,media,s3,d1,api]"

USER 1000:1000
ENTRYPOINT ["odysseia"]
