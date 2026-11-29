# Bridle

[![Check](https://github.com/laberning/bridle/actions/workflows/check.yml/badge.svg)](https://github.com/laberning/bridle/actions/workflows/check.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](https://github.com/laberning/bridle/blob/main/LICENSE)

Bridle is a serial protocol between a host, typically an ESP32, and a radio co-processor, a second small board that
drives radios the host cannot drive itself. The host decides what to send and when; the co-processor turns that into
precisely timed radio operations and reports what it hears, with the time it heard it. Bridle was written so that
[Home IO Control](https://github.com/laberning/home_io_control) can control 2.4 GHz io-homecontrol devices from Home
Assistant, and it is specified so that any other host and any other chip can use it.

If you only want to control devices, you do not need this repository: start at
[Home IO Control](https://github.com/laberning/home_io_control).

## What you need

| You are | What you need |
|---|---|
| A user of Home IO Control with 2.4 GHz devices | Nothing from here. The [2.4 GHz page of Home IO Control](https://github.com/laberning/home_io_control/blob/main/docs/2-4-ghz.md) leads you through the setup, and its [hardware page](https://github.com/laberning/home_io_control/blob/main/docs/hardware-2-4-ghz.md) says which boards to buy and how to wire them |
| Writing firmware for a co-processor | The [specification](SPECIFICATION.md), the `.ksy` file and the vectors, and the conformance runner of this repository. [Kite](https://github.com/laberning/kite) is a complete implementation for the nRF52840 to read |
| Writing a host driver | The same, from the other side of the link: the [specification](SPECIFICATION.md) and the vectors. Home IO Control's driver is an example |
| Using the PHY profiles for another protocol | Section 4 of the specification; see below for what is generic |

## What is generic and what exists for io-homecontrol

No message, profile or parameter of the protocol is named after io-homecontrol. A co-processor has one or more
radios, and each radio speaks one or more PHY profiles:

- `ieee802154_oqpsk_250k`: IEEE 802.15.4 O-QPSK at 250 kb/s on 2.4 GHz channels, with the start-of-frame delimiter
  set by the host;
- `gfsk_raw`: GFSK with no framing of its own: the host builds the frame, for sub-GHz FSK systems.

Everything a host does with them is generic: send a frame at a time and a frequency, receive frames with
timestamps, check a channel before sending, read a signal level, scan a list of frequencies, get statistics. A radio
protocol that uses one of the two profiles, whatever its name, can use all of these.

A few mechanisms are in the protocol because io-homecontrol needs them. Each is a capability a radio may offer or a
setting the host chooses, so a host with another protocol leaves them unused:

| Mechanism | Why io-homecontrol needs it | Where |
|---|---|---|
| Settable start-of-frame delimiter (`sfd`) | The 2.4 GHz variant uses a delimiter other than the 802.15.4 standard one, so a standard receiver drops its frames | Section 4 |
| Strobe | A receiver that wakes briefly and sleeps in between is woken by a timed burst of short frames before the main frame | Section 5 |
| Long preamble | The same wake-up at 868 MHz is a preamble of several hundred milliseconds | Section 5 |
| Idle scan with a hold | A controller that listens for wake-ups hops over three channels with dwells too short for a host to drive frame by frame, and stays on a channel while a frame arrives | Section 3.1 |
| Minimum frame length (`rx_min_psdu`) | The short frames of a strobe are counted instead of reported, so a host sees one event per frame that carries data | Section 4 |

Section 4 lists, after the profile table, what an io-homecontrol host requires of a radio.
[ADR 0001](docs/adr/0001-one-protocol-for-every-band-radios-offer-phy-profiles.md) gives the reasons.

## Where to go next

| I want to | Go to |
|---|---|
| Read the protocol | [Specification](SPECIFICATION.md) |
| See the layout of one message | [`bridle.ksy`](bridle.ksy), and the [message diagrams](https://laberning.github.io/bridle/diagrams.html) drawn from it, one per message |
| Check that my firmware conforms | Section 11 of the specification; the checks are listed in [`conformance.yaml`](conformance.yaml), and [the conformance list of the release](https://github.com/laberning/bridle/blob/main/release/CONFORMANCE.md) says what each implementation has passed |
| Understand why it is built this way | [Architecture Decision Records](docs/adr/README.md) |
| Browse the specification, the diagrams and the decisions in one place | The [Bridle site](https://laberning.github.io/bridle/) |
| Change the protocol or cut a release | [Contributing](https://github.com/laberning/bridle/blob/main/CONTRIBUTING.md) |

## Part of

The three parts of the project that adds 2.4 GHz io-homecontrol to Home Assistant:

- [Home IO Control](https://github.com/laberning/home_io_control): the ESPHome component and the user documentation. Start here.
- [Kite](https://github.com/laberning/kite): firmware for the radio co-processor, the reference implementation of Bridle.
- [Bridle](https://github.com/laberning/bridle): the protocol between the ESP32 and the co-processor.

## Getting help

If you use the devices and something does not work, open an issue in
[Home IO Control](https://github.com/laberning/home_io_control/issues), whichever part causes it. Open an issue here
only for an error or a gap in the specification.

## Acknowledgments

[maser228](https://github.com/maser228) captured the 2.4 GHz io-homecontrol variant on a real VELUX installation and
tests the protocol against it in the field. Those captures and field tests are what the protocol was tried against.

## Licence

MIT, see [LICENSE](https://github.com/laberning/bridle/blob/main/LICENSE).
