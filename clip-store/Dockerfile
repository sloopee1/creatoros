FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg bzip2 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir numpy==2.2.6 sherpa-onnx==2.0.4
# The speech model (NVIDIA Parakeet TDT 0.6B v2, CC BY 4.0), from sherpa-onnx's own releases. Needed once.
ADD https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2 /tmp/m.tar.bz2
RUN mkdir /model && tar -xjf /tmp/m.tar.bz2 -C /model --strip-components=1 && rm -rf /tmp/m.tar.bz2 /model/test_wavs
CMD ["nice", "-n", "15", "python", "-u", "/store/watch.py"]
