#!/bin/sh

sudo chsh -s "$(which zsh)" "$USER"

curl https://raw.githubusercontent.com/lordmathis/dotfiles/main/install.sh | zsh -s -- common
