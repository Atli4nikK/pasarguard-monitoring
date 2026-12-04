FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY panel/requirements-geoip.txt /tmp/requirements-geoip.txt
RUN pip install --no-cache-dir -r /tmp/requirements-geoip.txt
COPY panel/ /app/panel/
COPY static/ /app/static/
COPY LICENSE THIRD_PARTY.md /app/
# Root нужен только для чтения env 0600; entrypoint сразу меняет UID/GID.
ENTRYPOINT ["python", "/app/panel/container_entrypoint.py"]
CMD ["python", "/app/panel/server.py", "--host", "0.0.0.0"]
