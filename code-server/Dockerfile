FROM codercom/code-server:latest

RUN sudo DEBIAN_FRONTEND=noninteractive apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y zsh bat jq

# uv
RUN curl -LsSf https://astral.sh/uv/install.sh | sh

# nvm
RUN curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.4/install.sh | bash

# Go
RUN GOARCH=$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/') && \
    curl -LsSf https://go.dev/dl/go1.26.2.linux-${GOARCH}.tar.gz | sudo tar -C /usr/local -xzf -

# opencode
RUN curl -fsSL https://opencode.ai/v2/install | bash
ENV PATH="/home/coder/.opencode/bin:${PATH}"

# set zsh
COPY set-zsh.sh /entrypoint.d/

# skills
COPY install-skills.sh /entrypoint.d/

# git
COPY set-git.sh /entrypoint.d/

# serve supervisor; the command of the opencode-serve compose service
COPY opencode-serve.sh /usr/local/bin/opencode-serve

