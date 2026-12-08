# Use one shell for all commands in a target recipe
.ONESHELL:
# Commands
.PHONY: help build name list launch mount umount bootstrap up down ssh destroy lint upgrade force-upgrade unit
# Set default goal
.DEFAULT_GOAL := help
# Use bash shell in Make instead of sh
SHELL := /bin/bash
# Charm variables
CHARM_NAME := prometheus-node-exporter
CHARM_STORE_URL := cs:~huntdatacenter/prometheus-node-exporter
CHARM_HOMEPAGE := https://github.com/huntdatacenter/prometheus-node-exporter-charm/
CHARM_BUGS_URL := https://github.com/huntdatacenter/prometheus-node-exporter-charm/issues
CHARM_BUILD_DIR := /tmp/charm-builds
CHARM_PATH := $(CHARM_BUILD_DIR)/$(CHARM_NAME)
# Packed charm to deploy: make CHARM_BASE=24.04 deploy
CHARM_BASE ?= 26.04
CHARM_ARCH ?= $(shell dpkg --print-architecture 2>/dev/null || echo amd64)
CHARM_FILE = ./$(CHARM_NAME)_ubuntu@$(CHARM_BASE)-$(CHARM_ARCH).charm

UBUNTU_VERSION = resolute
MOUNT_TARGET = /home/ubuntu/$(DIR_NAME)
DIR_NAME = "$(shell basename $(shell pwd))"
VM_NAME = juju-dev--$(DIR_NAME)

name:  ## Print name of the VM
	echo "$(VM_NAME)"

list:  ## List existing VMs
	multipass list

launch:
	# cloud-init exits 2 when done with recoverable errors (warnings, deprecations); fail only on real errors
	multipass launch $(UBUNTU_VERSION) -v --timeout 3600 --name $(VM_NAME) --memory 4G --cpus 4 --disk 50G --cloud-init juju.yaml \
	&& { multipass exec $(VM_NAME) -- cloud-init status --long || [ $$? -eq 2 ]; }

# MacOS: Assure allowed in System settings > Privacy > Full disk access for multipassd
mount:
	multipass mount --type 'classic' --uid-map $(shell id -u):1000 --gid-map $(shell id -g):1000 $(PWD) $(VM_NAME):$(MOUNT_TARGET)

umount:
	multipass umount $(VM_NAME):$(MOUNT_TARGET)

bootstrap:
	$(eval ARCH := $(shell multipass exec $(VM_NAME) -- dpkg --print-architecture))
	multipass exec $(VM_NAME) -- juju bootstrap localhost lxd --bootstrap-constraints arch=$(ARCH) \
	&& multipass exec $(VM_NAME) -- juju add-model default

up: launch mount bootstrap ssh  ## Start a VM

fwd:  ## Forward app port: make unit=prometheus/0 port=9090 fwd
	$(eval VMIP := $(shell multipass exec $(VM_NAME) -- hostname -I | cut -d' ' -f1))
	echo "Opening browser: http://$(VMIP):$(port)"
	bash -c "(sleep 1; open 'http://$(VMIP):$(port)') &"
	multipass exec $(VM_NAME) -- juju ssh $(unit) -N -L 0.0.0.0:$(port):0.0.0.0:$(port)

down:  ## Stop the VM
	multipass down $(VM_NAME)

ssh:  ## Connect into the VM
	multipass exec -d $(MOUNT_TARGET) $(VM_NAME) -- bash

destroy:  ## Destroy the VM
	multipass delete -v --purge $(VM_NAME)

login:
	charmcraft login --export ~/charmcraft-auth; export CHARMCRAFT_AUTH=$(cat ~/charmcraft-auth)

# Release with a resource revision holding an EMPTY file, so units use the embedded
# node_exporter (a non-empty resource overrides it, e.g. old revisions' binaries).
upload: login build  ## Build and upload charms: make resource=node-exporter:<empty-file-rev> upload
	for charm in prometheus-node-exporter_*.charm; do \
		charmcraft upload --name huntdatacenter-prometheus-node-exporter --release latest/stable "$$charm" --resource $(resource); \
	done


lint: ## Run linter
	tox -e lint


build: ## Build charm
	# bash -c "git describe --tags --always > ./version"
	tox -e build
	rm -f ./version


deploy: ## Deploy charm
	juju deploy $(CHARM_FILE) --base ubuntu@$(CHARM_BASE)


upgrade: ## Upgrade charm
	juju refresh $(CHARM_NAME) --path $(CHARM_FILE)


force-upgrade: ## Force upgrade charm
	juju refresh $(CHARM_NAME) --path $(CHARM_FILE) --force-units


unit: ## Run unit tests
	tox -e unit


test-jammy-bundle: ## Deploy Jammy (22.04) test bundle
	tox -e test-jammy


test-noble-bundle: ## Deploy Noble (24.04) test bundle
	tox -e test-noble


test-resolute-bundle: ## Deploy Resolute (26.04) test bundle
	tox -e test-resolute


push: clean build generate-repo-info ## Push charm to stable channel
	@echo "Publishing $(CHARM_STORE_URL)"
	@export rev=$$(charm push $(CHARM_PATH) $(CHARM_STORE_URL) 2>&1 \
		| tee /dev/tty | grep url: | cut -f 2 -d ' ') \
	&& charm release --resource node-exporter-1 --channel stable $$rev \
	&& charm grant $$rev --acl read everyone \
	&& charm set $$rev extra-info=$$(git rev-parse --short HEAD) \
		bugs-url=$(CHARM_BUGS_URL) homepage=$(CHARM_HOMEPAGE)


clean: ## Clean .tox and build
	@echo "Cleaning files"
	@if [ -d $(CHARM_PATH) ] ; then rm -r $(CHARM_PATH) ; fi
	@if [ -d .tox ] ; then rm -r .tox ; fi


# Internal targets
clean-repo:
	@if [ -n "$$(git status --porcelain)" ]; then \
		echo '!!! Hard resetting repo and removing untracked files !!!'; \
		git reset --hard; \
		git clean -fdx; \
	fi

generate-repo-info:
	@if [ -f $(CHARM_PATH)/repo-info ] ; then rm -r $(CHARM_PATH)/repo-info ; fi
	@echo "commit: $$(git rev-parse HEAD)" >> $(CHARM_PATH)/repo-info
	@echo "commit-short: $$(git rev-parse --short HEAD)" >> $(CHARM_PATH)/repo-info
	@echo "branch: $$(git rev-parse --abbrev-ref HEAD)" >> $(CHARM_PATH)/repo-info
	@echo "generated: $$(date -u)" >> $(CHARM_PATH)/repo-info


# Display target comments in 'make help'
help: ## Show this help
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {sub("\\\\n",sprintf("\n%22c"," "), $$2);printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
