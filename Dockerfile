FROM python:3.12-slim
WORKDIR /srv/payguard
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PAYGUARD_PUBLIC_DEMO=1 PAYGUARD_PLANNER=rules
COPY backend/requirements.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --create-home payguard
COPY backend/app app
COPY backend/verify_razorpay_checkout.py verify_razorpay_checkout.py
USER payguard
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
