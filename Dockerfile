FROM node:22-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TRIAGE_MODEL_CACHE=/app/model
WORKDIR /app/backend
COPY backend/requirements-demo.txt backend/requirements-eval.txt ./
RUN pip install --no-cache-dir -r requirements-demo.txt
COPY backend/ ./
# Bake the embedding model into the image so a cold start does not download it.
RUN python -c "from app.services.search import Embedder; Embedder('/app/model')"
COPY --from=frontend /app/frontend/dist /app/frontend/dist
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
