FROM python:3.11-slim

WORKDIR /app
COPY src ./src
RUN python3 -m zipapp src -p "/usr/bin/env python3" -o /app/WorkStudio && chmod +x /app/WorkStudio

ENV STUDIO_DB_PATH=/data/studio.db
VOLUME ["/data"]
EXPOSE 8080

CMD ["python3", "/app/WorkStudio", "--daemon", "--host", "0.0.0.0", "--port", "8080"]
