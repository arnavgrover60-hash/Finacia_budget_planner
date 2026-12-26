# Smart EMI Reminder & Collection Assistant
# Python (Flask + gunicorn) with Node.js available for the nodemailer
# portal-OTP bridge in services/nodemailer_mail.js.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Node.js — required by services/nodemailer_mail.js to send portal OTPs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python dependencies first so this layer stays cached.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Nodemailer, resolved by `require("nodemailer")` from /app/services/.
COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund

# Application code.
COPY . .

# Seed database copied to the volume on first boot (see entrypoint.sh).
RUN mkdir -p /data && chown -R nobody:nogroup /app /data

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

USER nobody

# Fly injects PORT; default to 8080 so it also runs anywhere else.
ENV PORT=8080 \
    DATABASE_URL=sqlite:////data/database.db

EXPOSE 8080

ENTRYPOINT ["/entrypoint.sh"]
