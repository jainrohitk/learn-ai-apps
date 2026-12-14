FROM python:3.12.12-slim-bookworm
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py index.html ./
RUN useradd --create-home --uid 10001 appuser
USER 10001
EXPOSE 8080
CMD ["python", "server.py"]
