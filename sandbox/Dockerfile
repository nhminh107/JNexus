FROM python:3.12-slim
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 \
    pandas==2.2.3 \
    numpy==2.2.6 \
    scipy==1.15.2 \
    matplotlib==3.10.1 \
    seaborn==0.13.2 \
    openpyxl==3.1.5 \
    pyarrow==19.0.1 \
    duckdb==1.2.1
ENV HOME=/tmp OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MPLBACKEND=Agg MPLCONFIGDIR=/tmp/matplotlib
COPY worker.py /opt/worker.py
WORKDIR /workspace
USER 65534:65534
ENTRYPOINT ["python", "-I", "-u", "/opt/worker.py"]
