FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ZHIHU_DATA_DIR=/app/data

WORKDIR /app

COPY pyproject.toml constraints.txt README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir -c constraints.txt . \
    && useradd --system --create-home --uid 1000 zhihu \
    && install -d -m 0700 -o zhihu -g zhihu /app/data

USER zhihu

VOLUME ["/app/data"]

CMD ["zhihu-bot"]
