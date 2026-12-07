FROM docker.io/sbx/shell-docker-image@sha256:34ec565446e727b4fbded6502a25e2cdce3dd55f13b9be8a5267f174be5c3de6

USER root
COPY requirements.txt /tmp/wizolt-requirements.txt
RUN uv venv --python /usr/bin/python3 /opt/wizolt \
    && uv --no-cache pip install --python /opt/wizolt/bin/python \
        --require-hashes --only-binary :all: -r /tmp/wizolt-requirements.txt \
    && ln -s /opt/wizolt/bin/wizolt /usr/local/bin/wizolt

USER agent
WORKDIR /home/agent/workspace
ENTRYPOINT ["wizolt"]
CMD []
