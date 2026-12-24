ARG BASE_IMAGE=debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
FROM ${BASE_IMAGE}

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        python3 \
        coreutils \
        util-linux \
        bubblewrap \
        ca-certificates \
        curl \
        git \
        passwd \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -U -u 1000 -s /bin/bash agent \
    && groupadd -g 10001 worker \
    && useradd -M -u 10001 -g 10001 \
        -s /usr/sbin/nologin worker

USER agent
WORKDIR /home/agent

CMD ["/bin/bash"]
