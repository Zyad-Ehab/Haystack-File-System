FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /data/volumes
EXPOSE 8001

# ONE worker, always. The volume's append lock and the offset index are
# per-process state; a second worker would write to the same file under a
# different lock. Scale out with more volumes on more nodes, not more workers.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001", \
     "--workers", "1", "--timeout-keep-alive", "30"]
