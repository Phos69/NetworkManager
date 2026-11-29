FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/Phos69/NetworkManager"
WORKDIR /opt/network-manager
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping && rm -rf /var/lib/apt/lists/*
COPY requirements-web.txt LICENSE ./
RUN pip install --no-cache-dir -r requirements-web.txt
COPY src/network_manager ./network_manager
ENV NM_DATA=/data/network-manager
EXPOSE 8099
CMD ["python", "-m", "network_manager.web", "--ingress"]
