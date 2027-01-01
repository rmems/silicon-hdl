// SPDX-License-Identifier: MIT OR Apache-2.0
// cosim_uart_pty.cpp
// Canonical source: spikenaut-soc-sv/tb
//
// Verilator harness (#54): exposes spikenaut_soc_basys3_top's physical UART
// pins as a host serial device, so a host program that only knows how to open
// a port -- the real silicon-bridge crate, scripts/host_e2e_check.py -- talks
// to the real RTL through the same call it would use on a Basys 3.
//
// Bytes are serialized onto uart_rx and demodulated off uart_tx at the true 868
// clocks per bit, so the whole chain under UartRx/UartTx/SocProtocolFsm is
// exercised, not a byte-level shortcut. The clock runs as fast as the simulation
// can: slower than 100 MHz, so wall-clock time is dilated. That is harmless for
// logic but a host's I/O timeout has to allow for it.
//
// This proves the host path against the RTL. It does not prove pins, timing,
// the FTDI bridge, or the bitstream -- see docs/host-soc-e2e.md.
//
// Usage (see scripts/cosim_host_e2e.sh): cosim_uart_pty --sw 0x2A5A --port-file F
// The slave device path is written to F once the design is out of reset.

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdlib.h>
#include <termios.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <string>

#include <verilated.h>

#include "Vspikenaut_soc_basys3_top.h"

namespace {

// Basys3_Top.sv CLK_FREQ / BAUD_RATE, same integer division UartRx/UartTx use.
constexpr uint32_t kClksPerBit = 100000000 / 115200;
constexpr int kResetCycles = 8;

volatile sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

// Drives uart_rx: start bit, eight data bits LSB first, stop bit.
class UartLineDriver {
  public:
    void push(uint8_t byte) { queue_.push_back(byte); }
    size_t backlog() const { return queue_.size(); }

    // Line level for the coming cycle.
    bool next_level() {
        if (bits_left_ == 0) {
            if (queue_.empty()) return true;
            shift_ = static_cast<uint16_t>((0x100u | queue_.front()) << 1);  // stop, data, start
            queue_.pop_front();
            bits_left_ = 10;
            clocks_left_ = kClksPerBit;
        }
        const bool level = shift_ & 1u;
        if (--clocks_left_ == 0) {
            shift_ >>= 1;
            --bits_left_;
            clocks_left_ = kClksPerBit;
        }
        return level;
    }

  private:
    std::deque<uint8_t> queue_;
    uint16_t shift_ = 0;
    int bits_left_ = 0;
    uint32_t clocks_left_ = 0;
};

// Demodulates uart_tx by mid-bit sampling. A bad stop bit is a framing error,
// which is a design failure rather than a byte to forward.
class UartLineMonitor {
  public:
    // Returns true when `byte` holds a newly completed character.
    bool sample(bool level, uint8_t& byte) {
        switch (state_) {
            case State::Idle:
                if (!level) {
                    state_ = State::Start;
                    clocks_left_ = kClksPerBit / 2;
                }
                break;
            case State::Start:
                if (--clocks_left_ == 0) {
                    if (level) {
                        state_ = State::Idle;  // glitch, not a start bit
                    } else {
                        state_ = State::Data;
                        bit_ = 0;
                        shift_ = 0;
                        clocks_left_ = kClksPerBit;
                    }
                }
                break;
            case State::Data:
                if (--clocks_left_ == 0) {
                    shift_ |= static_cast<uint8_t>(level) << bit_;
                    clocks_left_ = kClksPerBit;
                    if (++bit_ == 8) state_ = State::Stop;
                }
                break;
            case State::Stop:
                if (--clocks_left_ == 0) {
                    state_ = State::Idle;
                    if (level) {
                        byte = shift_;
                        return true;
                    }
                    ++framing_errors_;
                }
                break;
        }
        return false;
    }

    uint64_t framing_errors() const { return framing_errors_; }

  private:
    enum class State { Idle, Start, Data, Stop };
    State state_ = State::Idle;
    uint32_t clocks_left_ = 0;
    int bit_ = 0;
    uint8_t shift_ = 0;
    uint64_t framing_errors_ = 0;
};

// Publish atomically: the launcher polls for this file and must never read a
// half-written path.
bool publish_text(const std::string& path, const char* value) {
    const std::string tmp = path + ".tmp";
    FILE* f = std::fopen(tmp.c_str(), "w");
    if (f == nullptr) return false;
    const int written = std::fprintf(f, "%s\n", value);
    const int closed = std::fclose(f);
    if (written < 0 || closed != 0) return false;
    return std::rename(tmp.c_str(), path.c_str()) == 0;
}

bool write_all(int fd, uint8_t byte) {
    while (!g_stop) {
        const ssize_t n = ::write(fd, &byte, 1);
        if (n == 1) return true;
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && errno != EAGAIN) return false;
        pollfd writable{fd, POLLOUT, 0};
        if (poll(&writable, 1, 10) < 0 && errno != EINTR) return false;
    }
    return true;  // Shutdown can leave the final byte unsent.
}

int run_uart(Vspikenaut_soc_basys3_top& top, int master, const std::string& tick_file) {
    // Basys3_Top STEP_DIV: 100 MHz fabric, 1 kHz logical tick.
    constexpr uint64_t cycles_per_tick = 100'000;
    UartLineDriver rx_line;
    UartLineMonitor tx_line;
    uint64_t cycles = 0;
    uint64_t bytes_to_soc = 0;
    uint64_t bytes_from_soc = 0;
    const auto started = std::chrono::steady_clock::now();

    while (!g_stop) {
        // Stimulus on the falling edge, sampling after the rising edge: the same
        // discipline as the SystemVerilog testbenches.
        top.clk = 0;
        top.uart_rx = rx_line.next_level();
        top.eval();
        top.clk = 1;
        top.eval();
        ++cycles;
        if (!tick_file.empty() && cycles % cycles_per_tick == 0 &&
            !publish_text(tick_file, std::to_string(cycles / cycles_per_tick).c_str())) {
            std::perror("cosim_uart_pty: tick file");
            return 2;
        }

        uint8_t byte = 0;
        if (tx_line.sample(top.uart_tx != 0, byte)) {
            ++bytes_from_soc;
            if (!write_all(master, byte)) {
                std::perror("cosim_uart_pty: pty write");
                return 2;
            }
        }

        // Once per bit time is far more often than a host can fill the backlog.
        if (cycles % kClksPerBit == 0 && rx_line.backlog() < 64) {
            uint8_t in[64];
            const ssize_t n = ::read(master, in, sizeof in);
            for (ssize_t i = 0; i < n; ++i) rx_line.push(in[i]);
            if (n > 0) bytes_to_soc += static_cast<uint64_t>(n);
        }
    }

    const std::chrono::duration<double> wall = std::chrono::steady_clock::now() - started;
    std::fprintf(stderr,
                 "cosim_uart_pty: cycles=%llu wall=%.2fs (%.1f MHz) to_soc=%llu from_soc=%llu "
                 "framing_errors=%llu\n",
                 static_cast<unsigned long long>(cycles), wall.count(),
                 static_cast<double>(cycles) / wall.count() / 1e6,
                 static_cast<unsigned long long>(bytes_to_soc),
                 static_cast<unsigned long long>(bytes_from_soc),
                 static_cast<unsigned long long>(tx_line.framing_errors()));
    return tx_line.framing_errors() == 0 ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);

    unsigned long sw = 0;
    std::string port_file;
    std::string tick_file;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--sw") == 0 && i + 1 < argc) {
            sw = std::strtoul(argv[++i], nullptr, 0);
        } else if (std::strcmp(argv[i], "--port-file") == 0 && i + 1 < argc) {
            port_file = argv[++i];
        } else if (std::strcmp(argv[i], "--tick-file") == 0 && i + 1 < argc) {
            tick_file = argv[++i];
        }
    }
    if (port_file.empty() || sw > 0xFFFF) {
        std::fprintf(stderr, "usage: cosim_uart_pty --sw 0xNNNN --port-file PATH [--tick-file PATH]\n");
        return 2;
    }

    const int master = posix_openpt(O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (master < 0 || grantpt(master) != 0 || unlockpt(master) != 0) {
        std::perror("cosim_uart_pty: pty");
        return 2;
    }
    const char* slave_name = ptsname(master);
    // Held open for the whole run: without it the master reads EIO the moment a
    // host closes the port, and a second host session could not attach.
    const int slave_keepalive = open(slave_name, O_RDWR | O_NOCTTY);
    termios raw{};
    if (slave_keepalive < 0 || tcgetattr(slave_keepalive, &raw) != 0) {
        std::perror("cosim_uart_pty: slave");
        return 2;
    }
    cfmakeraw(&raw);
    tcsetattr(slave_keepalive, TCSANOW, &raw);

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    Vspikenaut_soc_basys3_top top;
    top.sw = static_cast<uint16_t>(sw);
    top.uart_rx = 1;
    top.rst_n = 1;  // The rst_n port is the active-high BTNC button.
    for (int i = 0; i < kResetCycles; ++i) {
        top.clk = 0;
        top.eval();
        top.clk = 1;
        top.eval();
    }
    top.rst_n = 0;

    if (!tick_file.empty() && !publish_text(tick_file, "0")) {
        std::perror("cosim_uart_pty: tick file");
        return 2;
    }
    if (!publish_text(port_file, slave_name)) {
        std::perror("cosim_uart_pty: port file");
        return 2;
    }
    std::fprintf(stderr, "cosim_uart_pty: %s sw=0x%04lX\n", slave_name, sw);

    const int status = run_uart(top, master, tick_file);
    top.final();
    close(slave_keepalive);
    close(master);
    return status;
}
