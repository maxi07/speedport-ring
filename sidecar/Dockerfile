FROM python:3.13-alpine
WORKDIR /app
COPY custom_components/speedport_ring /app/speedport_ring
COPY sidecar/relay.py /app/relay.py
USER 65532:65532
CMD ["python3", "/app/relay.py"]
