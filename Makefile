PYTHON      ?= $(shell command -v python3.14 || command -v python3)
BUILD_PY    ?= /usr/bin/python3
SWIFTC      ?= swiftc

.PHONY: all build pypi upload testpypi test install autostart uninstall clean

all: build test

build:
	@mkdir -p bin
	$(SWIFTC) -O -framework CoreBluetooth -framework Foundation macmonitor/native/MacMonitorBLEHelper.swift -o bin/macmonitor-ble-helper
	$(SWIFTC) -O -framework AppKit -framework Foundation macmonitor/native/MacMonitorMenuBar.swift -o bin/macmonitor-menubar

pypi:
	rm -rf dist build *.egg-info
	$(BUILD_PY) setup.py sdist bdist_wheel

upload:
	twine upload dist/*

testpypi:
	twine upload --repository testpypi dist/*

test:
	PYTHONPATH=. $(PYTHON) -m unittest discover -s tests -v

install:
	./install.sh

autostart:
	PYTHONPATH=. $(PYTHON) -m macmonitor.main autostart enable

uninstall:
	./uninstall.sh

clean:
	rm -rf bin dist build *.egg-info **/__pycache__
