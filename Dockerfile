FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY db ./db
COPY scripts ./scripts
COPY tests ./tests
COPY proofs ./proofs
COPY eval ./eval
COPY data/setuhaul ./data/setuhaul
RUN pip install --no-cache-dir .
ENV PYTHONPATH=/app/src:/app
CMD ["uvicorn", "setuhaul.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
