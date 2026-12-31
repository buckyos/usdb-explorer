# Operator-built optional image. Supply reviewed, digest-pinned bookworm base images.
ARG RUST_IMAGE
ARG RUNTIME_IMAGE
FROM ${RUST_IMAGE} AS build

RUN apt-get update && apt-get install -y --no-install-recommends \
    clang libclang-dev cmake pkg-config git && rm -rf /var/lib/apt/lists/*
WORKDIR /src
ENV ELECTRS_REV=251e99dbc49be93ca61fbc2541d7219374a3cf80
RUN git init && git remote add origin https://github.com/Blockstream/electrs.git \
    && git fetch --depth 1 origin "$ELECTRS_REV" \
    && git checkout --detach FETCH_HEAD && test "$(git rev-parse HEAD)" = "$ELECTRS_REV"
RUN cargo build --locked --release --bin electrs --jobs 2

FROM ${RUNTIME_IMAGE}
LABEL org.opencontainers.image.source="https://github.com/Blockstream/electrs" \
      org.opencontainers.image.revision="251e99dbc49be93ca61fbc2541d7219374a3cf80"
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /auth /data
COPY --from=build /src/target/release/electrs /usr/local/bin/electrs
COPY --from=build /src/LICENSE /usr/share/doc/electrs/LICENSE
USER 65532:65532
RUN /usr/local/bin/electrs --help | grep -q -- '--jsonrpc-import'
ENTRYPOINT ["/usr/local/bin/electrs"]
