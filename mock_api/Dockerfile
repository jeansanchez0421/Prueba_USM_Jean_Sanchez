FROM python:3.12-slim
WORKDIR /app
COPY mock_api/server.py /app/server.py
COPY data /data
ENV DATA_DIR=/data PORT=8000
EXPOSE 8000
CMD ["python", "/app/server.py"]
