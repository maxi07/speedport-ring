FROM python:3.13-alpine
WORKDIR /app
RUN mkdir /app/speedport_ring && touch /app/speedport_ring/__init__.py
COPY custom_components/speedport_ring/const.py custom_components/speedport_ring/sip.py /app/speedport_ring/
COPY sidecar/relay.py /app/relay.py
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 65532:65532
CMD ["python3", "/app/relay.py"]
