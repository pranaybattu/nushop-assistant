FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements.txt -e . \
    && useradd --system --no-create-home app \
    && mkdir -p data/build logs \
    && chown app data/build logs
COPY data/raw ./data/raw
COPY eval ./eval
COPY assistant_config.yaml expected_counts.json ./
USER app
RUN python -m nushop.build
CMD ["python", "-m", "nushop", "--no-llm", "ask", "navy shirt in L under 1500"]
