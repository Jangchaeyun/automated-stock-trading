# 백엔드(FastAPI + 자동매매). 프론트엔드는 Dockerfile.web이 따로 만든다.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
RUN mkdir -p /app/data

EXPOSE 8000

# 워커는 반드시 1개. 자동매매 루프가 프로세스마다 하나씩 돌아서, 여러 개면 같은 주문이 중복될 수 있다.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
