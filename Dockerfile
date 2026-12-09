# 단일 컨테이너 배포용: 프론트 빌드 + FastAPI(자동매매 워커 1개).
# docker-compose의 web(Caddy) 경로는 Dockerfile.web을 그대로 쓴다.

FROM node:22-alpine AS frontend
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
COPY --from=frontend /web/dist ./frontend/dist
RUN mkdir -p /app/data

EXPOSE 8000

# 워커는 반드시 1개. 자동매매 루프가 프로세스마다 하나씩 돌아서, 여러 개면 주문이 중복될 수 있다.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
