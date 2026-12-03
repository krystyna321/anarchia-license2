# Jeden serwis na Renderze: serwer licencji (Node) + bot Discord (Python)
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends nodejs fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY bot/requirements.txt bot/requirements.txt
RUN pip install --no-cache-dir -r bot/requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["bash", "start.sh"]
