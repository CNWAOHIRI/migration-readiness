FROM python:3.12-slim
WORKDIR /app
COPY advisor.py advisor-demo.json large_demo.py review.py pipeline.py planning.py cutover.py ./
ENTRYPOINT ["python", "-u", "pipeline.py"]
