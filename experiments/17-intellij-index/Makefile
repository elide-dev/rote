.PHONY: build check run clean
PYTHON ?= python3

build:
	$(PYTHON) experiment.py build

check:
	$(PYTHON) test.py

run:
	$(PYTHON) test.py $(if $(GRAAL),--graal "$(GRAAL)")

clean:
	rm -rf build/plugins build/prefs.jar build/rote-intellij-index.zip
