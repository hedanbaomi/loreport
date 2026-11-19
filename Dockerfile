FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 byoh && mkdir /app/data && chown byoh /app/data
COPY server.py admin.py room.py storage.py scheduler.py game.py scenes.py ./
COPY web ./web
USER byoh
EXPOSE 18765
VOLUME ["/app/data"]
CMD ["python","server.py","--host","0.0.0.0","--port","18765"]
