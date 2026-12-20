FROM python:3.12-slim
WORKDIR /srv/jobscout
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/jobscout-browsers
COPY pyproject.toml .
RUN pip install --no-cache-dir '.[test]' && playwright install --with-deps chromium && useradd -m -u 10001 scout && mkdir -p /private && chown scout:scout /private && chmod 700 /private
COPY app app
COPY alembic.ini .
COPY migrations migrations
COPY tests tests
USER scout
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
