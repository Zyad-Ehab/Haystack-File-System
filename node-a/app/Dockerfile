FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

# ONE worker, by design. /stats counters are in-process integers (docs/01), so
# two workers would each report a different slice of the traffic and the numbers
# would depend on which worker answered. Scale the directory tier by adding a
# node behind a load balancer, not by adding workers here.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--timeout-keep-alive", "30"]
