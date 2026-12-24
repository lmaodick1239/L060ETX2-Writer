# UDP to COM Forwarder

Simple PySide6 desktop utility that listens for incoming UDP datagrams and writes their raw bytes directly to a COM/serial port.

## Run

From the repository root using the existing virtual environment:

```bash
.venv/bin/python forwarder/app.py
```

Or on Windows:

```powershell
.venv\Scripts\python.exe forwarder\app.py
```

If running standalone without the repo's `.venv`, install the two dependencies:

```bash
pip install PySide6-Essentials pyserial
```

## Defaults

- **UDP Bind IP**: `0.0.0.0`
- **UDP Port**: `13861` (matches the main L060ETX2 Writer UDP output port)
- **Baud Rate**: `38400`
