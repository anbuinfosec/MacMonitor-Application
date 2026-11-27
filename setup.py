from setuptools import find_packages, setup

setup(
    name="macmonitor",
    version="1.0.0",
    description="MacMonitor — macOS hardware telemetry agent, Menu Bar controller, and BLE GATT peripheral",
    author="Mohammad Alamin",
    author_email="contact@anbuinfosec.dev",
    url="https://github.com/anbuinfosec/MacMonitor",
    license="MIT",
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
