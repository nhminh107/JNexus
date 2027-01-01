FROM python:3.12-slim
RUN pip install --no-cache-dir pandas==2.2.3 numpy==2.2.6
ENV HOME=/tmp OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
COPY worker.py /opt/worker.py
WORKDIR /workspace
USER 65534:65534
ENTRYPOINT ["python", "-I", "-u", "/opt/worker.py"]
