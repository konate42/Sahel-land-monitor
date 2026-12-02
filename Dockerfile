FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SAHELGEO_DATA=/var/lib/sahel-geodegradation
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sahelgeo ./sahelgeo
COPY model ./model
RUN useradd --system --uid 10001 sahelgeo && install -d -o sahelgeo -g sahelgeo /var/lib/sahel-geodegradation
USER sahelgeo
EXPOSE 8092
CMD ["python", "-m", "uvicorn", "sahelgeo.api:app", "--host", "0.0.0.0", "--port", "8092"]
