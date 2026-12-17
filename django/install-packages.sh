#!/bin/bash

# Stop at the first failing command, so a broken setting fails the build
# instead of quietly giving a different environment.
set -e

pip install poetry==2.5.3

poetry config virtualenvs.in-project true # Creates a virtualenv in the project directory
poetry config virtualenvs.options.always-copy true # Ensures no symlinking in the virtualenv
poetry config virtualenvs.options.no-pip true # Don't install pip in the virtualenv

# Staging and production build without an argument, so $1 can be empty.
if [ "$1" = "DEVELOPMENT" ]; then
    poetry install --no-cache --with dev
else
    poetry install --no-cache
fi 