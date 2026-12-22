# Disposable measurement container for the stage 7a prototype.
# Today's guard needs bash, jq, perl, GNU grep/sed and python3 with PyYAML;
# the gate runner needs util-linux (unshare), GNU time and the Go toolchain.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends \
      bash jq perl python3 python3-yaml util-linux time procps git ca-certificates \
      golang-go file \
 && rm -rf /var/lib/apt/lists/*
# Root inside the throwaway container (unshare needs it); its own HOME, no host users.
ENV HOME=/work/home
WORKDIR /work
