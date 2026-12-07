FROM docker.io/sbx/shell-docker-image@sha256:34ec565446e727b4fbded6502a25e2cdce3dd55f13b9be8a5267f174be5c3de6

USER root
ARG WIZOLT_REVISION=30472297e774c756b5d89acf1014cd472f7530d0
RUN git init -q /tmp/wizolt-src \
    && git -C /tmp/wizolt-src fetch --depth=1 https://github.com/hit9/wizolt.git "$WIZOLT_REVISION" \
    && git -C /tmp/wizolt-src checkout -q --detach "$WIZOLT_REVISION" \
    && UV_PROJECT_ENVIRONMENT=/opt/wizolt uv --no-cache sync --project /tmp/wizolt-src \
        --locked --no-default-groups --no-editable --python /usr/bin/python3 \
    && ln -s /opt/wizolt/bin/wizolt /usr/local/bin/wizolt \
    && rm -rf /tmp/wizolt-src

COPY register_gateway.py /opt/wizolt/register_gateway.py

USER agent
WORKDIR /home/agent/workspace
ENTRYPOINT ["wizolt"]
CMD []
