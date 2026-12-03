FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN --mount=type=secret,id=pip_ca \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi && \
    pip install --no-cache-dir -r requirements.txt
COPY app.py ./
COPY static/ ./static/
RUN chmod a+r app.py static/* && chmod a+rx static && \
    install -d -o 65534 -g 65534 /var/lib/application-desk
ENV DESK_DB=/var/lib/application-desk/desk.sqlite
VOLUME ["/var/lib/application-desk"]
USER 65534:65534
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
