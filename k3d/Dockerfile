FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
WORKDIR /project
COPY bike/ bike/
RUN --mount=type=bind,source=model.json,target=/model.json \
    python -B -m bike.release /model.json image-model
USER 65532:65532
ENTRYPOINT ["python", "-B", "-m", "bike.serve"]
CMD ["--host", "0.0.0.0", "--port", "8780"]
