FROM python:3.10-slim

# =========================================================
# Root section: system install, image setup, user creation
# =========================================================
ARG MAMBO_UID=1000
ARG MAMBO_GID=1000
ARG MAMBO_USER=MAMBO

ENV PYTHONUNBUFFERED=1

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    gcc \
    ffmpeg \
    procps \
  && rm -rf /var/lib/apt/lists/* \
  && groupadd -g ${MAMBO_GID} ${MAMBO_USER} \
  && useradd -u ${MAMBO_UID} -g ${MAMBO_GID} -m -d /home/${MAMBO_USER} ${MAMBO_USER}

WORKDIR /app

# Install Python dependencies as root
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Prepare app directory ownership for the non-root user
RUN mkdir -p /app \
  && chown -R ${MAMBO_UID}:${MAMBO_GID} /app

# =========================================================
# Non-root section: app files and runtime
# =========================================================
USER ${MAMBO_USER}

ENV HOME=/home/${MAMBO_USER}

COPY --chown=${MAMBO_UID}:${MAMBO_GID} src/ ./src/
COPY --chown=${MAMBO_UID}:${MAMBO_GID} assets/ ./assets/

HEALTHCHECK --interval=30s --timeout=3s \
  CMD python3 -c 'import urllib.request; urllib.request.urlopen("http://0.0.0.0:8080/").getcode()' || exit 1

CMD ["python3", "-m", "src"]