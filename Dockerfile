FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 video
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
RUN mkdir /data && chown video:video /data
USER video
ENV VIDEO_DATA_DIR=/data
EXPOSE 8000
CMD ["video-workbench", "--transport", "http", "--host", "0.0.0.0", "--port", "8000"]
