FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# Debian security backports. Pin the versions until the base includes them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade \
      libzstd1=1.5.7+dfsg-1+deb13u1 \
      login.defs=1:4.17.4-2+deb13u1 \
      passwd=1:4.17.4-2+deb13u1 \
      zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY . .
RUN useradd --uid 10001 --create-home ayo \
    && install -d -m 0700 -o ayo -g ayo /app/instance
USER ayo
ENV PYTHONDONTWRITEBYTECODE=1
ENV BIND_HOST=0.0.0.0
EXPOSE 8000
VOLUME ["/app/instance"]
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('PORT','8000')+'/api/ready',timeout=3).close()"
CMD ["python", "scripts/ops/start_production.py"]
