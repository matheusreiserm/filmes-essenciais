# auth-gateway: confere o login do Firebase e assina os tokens de mídia que a borda exige
FROM python:3.11.18-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gateway.py .

# Mesmo UID do media-worker: no Linux, os dois leem a conta de serviço (secrets/, dono UID 1000, modo 600)
RUN useradd --no-create-home --uid 1000 gateway
USER gateway
EXPOSE 8081
CMD ["python", "-u", "gateway.py"]
