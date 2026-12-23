# Disposable measurement container for the stage 7b replay and stage 7a gate.
# Today's guard needs bash, jq, perl, GNU grep/sed and python3 with PyYAML;
# the gate runner needs util-linux (unshare), GNU time and the Go toolchain.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends \
      bash jq perl python3 python3-yaml util-linux time procps git ca-certificates \
      golang-go file \
 && rm -rf /var/lib/apt/lists/*
# Parse Codex code-mode calls as data with Acorn. Never run transcript code.
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends nodejs node-acorn \
 && rm -rf /var/lib/apt/lists/*
ENV HOME=/work/home
WORKDIR /work
