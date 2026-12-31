FROM python:3.13-alpine3.25@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e AS dependencies
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv --without-pip /opt/venv \
    && pip install --no-cache-dir --require-hashes --only-binary :all: \
        --target "$(/opt/venv/bin/python -c 'import site; print(site.getsitepackages()[0])')" \
        --requirement /tmp/requirements.txt

FROM python:3.13-alpine3.25@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
# The upgrade adds security fixes that are newer than the pinned base image. The
# service never installs packages, so the final image does not ship pip.
RUN apk upgrade --no-cache \
    && pip uninstall --yes pip \
    && addgroup -g 10001 app \
    && adduser -u 10001 -G app -D -H -s /sbin/nologin app \
    && mkdir -p /srv/app/prompts
COPY --from=dependencies /opt/venv /opt/venv
# Fixed modes, because a checkout with a strict umask would otherwise produce
# files that the service user cannot read. The directories exist already, since
# --chmod would apply to new ones as well.
COPY --chmod=644 *.py /srv/app/
COPY --chmod=644 prompts/*.txt /srv/app/prompts/

# Written to a file instead of the environment, so that a deployment cannot
# override what the image reports about itself.
ARG APP_VERSION
ARG GIT_COMMIT
RUN test -n "$APP_VERSION" && test -n "$GIT_COMMIT" \
    && printf '{"version":"%s","commit":"%s"}\n' "$APP_VERSION" "$GIT_COMMIT" \
        > /srv/app/build-info.json

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/opt/venv/bin/python", "-m", "uvicorn", "app.main:create_app", "--factory", \
    "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--no-server-header"]
