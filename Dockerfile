# Release Me as one container image. The website and the computers that scan both run it
# (docs/GOOGLE_WEBSITE_SETUP_PROMPT.md): the website with the default command, a scan with
# "python -m release_me.worker".

FROM python:3.13-slim-trixie AS models
COPY deploy/fetch_models.py /build/
RUN python /build/fetch_models.py /models

FROM python:3.13-slim-trixie
# ffmpeg reads programmes; poppler-utils reads release forms; Pango and HarfBuzz make the PDFs
# (https://doc.courtbouillon.org/weasyprint/stable/first_steps.html), with DejaVu as their fixed-width type.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg poppler-utils libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
# The service never runs as root. Buckets are mounted for this user (mount option uid=10001;gid=10001).
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin release
WORKDIR /app
COPY --from=models /models ./models
COPY deploy/constraints.txt pyproject.toml ./
COPY release_me ./release_me
RUN pip install --no-cache-dir --constraint constraints.txt ".[local,cloud,google]"
# HOME: a place this user can write, for the font cache.
ENV PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    RELEASE_ME_FACE_MODEL_DIR=/app/models
USER 10001
# Cloud Run says which port to listen on in PORT (https://docs.cloud.google.com/run/docs/container-contract).
CMD ["sh", "-c", "exec uvicorn release_me.api:app --host 0.0.0.0 --port ${PORT:-8080}"]
