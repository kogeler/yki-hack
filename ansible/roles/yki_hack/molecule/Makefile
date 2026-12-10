## Molecule wrapper targets for the yki_hack role.
##
## Naming hierarchy:
##   <scenario>-<driver>-<action>
##
## Scenarios x drivers:
##   default-podman-<action>   default scenario, podman-in-podman
##
## Supported actions:
##   test create converge verify idempotence destroy login reset prepare check

MOLECULE ?= molecule

THIS_DIR := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
ROLE_DIR := $(abspath $(THIS_DIR)..)

GIT_SHIM := GIT_DIR=/dev/null
BASE_CONFIG := molecule/shared/base.yml
MOLECULE_BASE := -c $(BASE_CONFIG)
PODMAN_ENV := $(GIT_SHIM)

.DEFAULT_GOAL := help

.PHONY: help
help:
	@echo "Molecule wrapper targets for the yki_hack role."
	@echo ""
	@echo "Scenarios x drivers:"
	@echo "  default-podman-<action>   default scenario, podman-in-podman"
	@echo ""
	@echo "Actions:"
	@echo "  test create converge verify idempotence destroy login reset prepare check"

default-podman-%:
	cd $(ROLE_DIR) && $(PODMAN_ENV) $(MOLECULE) $(MOLECULE_BASE) $* -s default

