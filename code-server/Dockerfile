FROM codercom/code-server:latest

RUN sudo DEBIAN_FRONTEND=noninteractive apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y zsh bat jq

# uv
RUN curl -LsSf https://astral.sh/uv/install.sh | sh

# nvm
RUN curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.4/install.sh | bash

# Go
RUN curl -LsSf https://go.dev/dl/go1.26.2.linux-amd64.tar.gz | sudo tar -C /usr/local -xzf - 

# opencode
RUN curl -fsSL https://opencode.ai/v2/install | bash
ENV PATH="/home/coder/.opencode/bin:${PATH}"

# set zsh
COPY set-zsh.sh /entrypoint.d/

# bridge supervisor; the command of the opencode-bridge compose service
COPY opencode-bridge.sh /usr/local/bin/opencode-bridge

