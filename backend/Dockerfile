FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install your private CSV profiler package here, for example:
# COPY csv_profiler_langchain_tool-*.whl /tmp/
# RUN pip install /tmp/csv_profiler_langchain_tool-*.whl

COPY app ./app
COPY skills ./skills
RUN mkdir -p /app/runtime

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
