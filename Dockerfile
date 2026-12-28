FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY web web
# The host's own proxy is the only thing that can reach us, so believe the address and https it reports.
ENV FORWARDED_ALLOW_IPS=*
# One process only: live calls and their answers are kept in its memory.
# An open customer page never finishes loading, so stop waiting for it and hang up properly.
CMD ["sh", "-c", "exec uvicorn app.server:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log --timeout-graceful-shutdown 3"]
