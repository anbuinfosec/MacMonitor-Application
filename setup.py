from pathlib import Path
from setuptools import find_packages, setup

this_directory = Path(__file__).parent
long_description = (this_directory / "README.md").read_text(encoding="utf-8")

setup(
    name="macmonitor",
    version="1.0.0",
    description="MacMonitor — macOS hardware telemetry agent, Menu Bar controller, and BLE GATT peripheral for ESP32 OLED",
    long_description=long_description,
    long_description_content_type="text/markdown",
    author="Mohammad Alamin",
    author_email="anbuinfosec@gmail.com",
    url="https://github.com/anbuinfosec/MacMonitor-Application",
    project_urls={
        "Homepage": "https://anbuinfosec.dev",
        "Repository": "https://github.com/anbuinfosec/MacMonitor-Application",
        "Issues": "https://github.com/anbuinfosec/MacMonitor-Application/issues",
    },
    license="MIT",
    classifiers=[
        "Development Status :: 5 - Production/Stable",
        "Environment :: MacOS X",
        "Environment :: No Input/Output (Daemon)",
        "Intended Audience :: Developers",
        "Intended Audience :: System Administrators",
        "License :: OSI Approved :: MIT License",
        "Operating System :: MacOS :: MacOS X",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Programming Language :: Python :: 3.14",
        "Topic :: System :: Hardware",
        "Topic :: System :: Monitoring",
    ],
    keywords=["macos", "telemetry", "ble", "bluetooth", "esp32", "oled", "menubar", "apple-silicon"],
    python_requires=">=3.11",
    packages=find_packages(include=["macmonitor", "macmonitor.*"]),
    package_data={"macmonitor": ["native/*.swift"]},
    include_package_data=True,
    entry_points={
        "console_scripts": [
            "macmonitor=macmonitor.main:main",
            "macmon=macmonitor.main:main",
        ]
    },
)
