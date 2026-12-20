FROM python:3.12-slim
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 HOME=/tmp
RUN pip install --no-cache-dir --only-binary=:all: --disable-pip-version-check \
    numpy==2.2.6 pandas==2.3.3 scipy==1.15.3 plotly==6.3.1
COPY worker.py /worker.py
USER 65534:65534
WORKDIR /tmp
ENTRYPOINT ["timeout", "-s", "KILL", "65", "python", "-I", "-B", "/worker.py"]
