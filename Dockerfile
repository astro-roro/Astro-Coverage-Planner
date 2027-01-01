FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=5555

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# This also brings in bundled_extensions/ (the Target Scheduler sync), which
# ACP loads by default, so a container needs no extensions mount for it.
# ACP_DISABLE_BUNDLED_EXTENSIONS=1 turns it off.
COPY . .

# Run as a normal user rather than root. A container that is only publishing
# a port does not need uid 0, and a bug that lets someone write a file should
# not be writing it as root into a mounted volume.
RUN useradd --system --create-home --uid 10001 acp \
    && mkdir -p /app/data \
    && chown -R acp:acp /app/data
USER acp

EXPOSE 5555

# Serve with waitress instead of Flask's dev server. Host/port still come
# from the HOST/PORT env vars above so `docker run -e PORT=...` keeps working.
# Waitress drops the headers a proxy adds unless told otherwise, and ACP needs
# them to tell a visitor a proxy passed on from someone at the same computer.
CMD ["sh", "-c", "waitress-serve --no-clear-untrusted-proxy-headers --host=$HOST --port=$PORT app:app"]
