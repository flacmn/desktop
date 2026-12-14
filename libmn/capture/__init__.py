"""Recording records, tapes and digital decks into the library.

inputs.py the audio inputs (a device through PortAudio; a file standing in for one, with faults, for tests and
development: $LIBMN_CAPTURE_FILE); levels.py the meter (sample and true peak, the gain to set); record.py a side
written to FLAC as it arrives, with its silence stop and the marks for dropped audio and clipping; transfer.py the
folder a transfer's sides live in until the album is filed, with transfer.json and transfer.log.
"""
