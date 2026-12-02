import weechat
import socket
import re

# Telnet Protocol Constants (RFC 854)
IAC  = 255  # 0xFF: Interpret As Command
DONT = 254  # 0xFE
DO   = 253  # 0xFD
WONT = 252  # 0xFC
WILL = 251  # 0xFB
SB   = 250  # 0xFA: Subnegotiation Begin
GA   = 249  # 0xF9: Go Ahead (common MUD prompt marker)
SE   = 240  # 0xF0: Subnegotiation End

# Register the WeeChat script
SCRIPT_NAME = "mud_irc"
SCRIPT_AUTHOR = "JefrenDraehd"
SCRIPT_VERSION = "1.0"
SCRIPT_LICENSE = "GPL3"
SCRIPT_DESC = "Connects directly to a MUD and translates ANSI colors to IRC/WeeChat format"

# Buffer to hold incomplete Telnet sequences across TCP chunks
telnet_buffer = bytearray()

def process_telnet_bytes(raw_bytes, sock):
    """
    Filters Telnet IAC sequences from raw socket bytes, replies to
    negotiations so the server doesn't stall, and returns clean text bytes.
    """
    global telnet_buffer
    telnet_buffer.extend(raw_bytes)
    clean_output = bytearray()
    
    i = 0
    n = len(telnet_buffer)
    
    while i < n:
        byte = telnet_buffer[i]
        
        if byte == IAC:
            # Need at least 2 bytes to inspect the command
            if i + 1 >= n:
                break
                
            cmd = telnet_buffer[i + 1]
            
            # Escaped 0xFF literal byte (IAC IAC)
            if cmd == IAC:
                clean_output.append(IAC)
                i += 2
                
            # 3-byte negotiation commands: IAC <WILL|WONT|DO|DONT> <OPTION>
            elif cmd in (WILL, WONT, DO, DONT):
                if i + 2 >= n:
                    break  # Wait for option byte in next packet
                option = telnet_buffer[i + 2]
                
                # Politely decline all server feature requests (GMCP, MCCP, ECHO, etc.)
                if cmd == DO and sock:
                    sock.sendall(bytes([IAC, WONT, option]))
                elif cmd == WILL and sock:
                    sock.sendall(bytes([IAC, DONT, option]))
                    
                i += 3
                
            # Subnegotiation block: IAC SB <OPTION> ... IAC SE
            elif cmd == SB:
                # Find the closing IAC SE sequence
                se_index = -1
                j = i + 2
                while j < n - 1:
                    if telnet_buffer[j] == IAC and telnet_buffer[j + 1] == SE:
                        se_index = j
                        break
                    j += 1
                    
                if se_index == -1:
                    break  # Incomplete subnegotiation; wait for IAC SE
                    
                # Advance past IAC SE (discarding subnegotiation payload)
                i = se_index + 2
                
            # 2-byte commands like IAC GA (Go Ahead) or IAC NOP
            else:
                i += 2
        else:
            clean_output.append(byte)
            i += 1
            
    # Keep any trailing incomplete IAC sequence for the next read callback
    del telnet_buffer[:i]
    return bytes(clean_output)

if weechat.register(SCRIPT_NAME, SCRIPT_AUTHOR, SCRIPT_VERSION, SCRIPT_LICENSE, SCRIPT_DESC, "", ""):
    # Global state to keep track of the socket, hook, and buffer
    mud_sock = None
    fd_hook = None
    mud_buffer = None

    # ANSI to IRC Color Mapping Array
    # Matches ANSI: 30, 31, 32, 33, 34, 35, 36, 37
    # Maps to IRC: White/Grey, Red, Green, Yellow, Blue, Magenta, Cyan, White
    ANSI_TO_IRC = {
        '30': '\x0301', # Black
        '31': '\x0305', # Dark Red
        '32': '\x0303', # Dark Green
        '33': '\x0307', # Orange/Brown
        '34': '\x0302', # Dark Blue
        '35': '\x0306', # Dark Magenta
        '36': '\x0310', # Teal/Cyan
        '37': '\x0315', # Light Grey
        '90': '\x0314', # Dark Grey
        '91': '\x0304', # Bright Red
        '92': '\x0309', # Bright Green
        '93': '\x0308', # Yellow
        '94': '\x0312', # Bright Blue
        '95': '\x0313', # Bright Magenta
        '96': '\x0311', # Bright Cyan
        '97': '\x0300', # White
    }

    def ansi_to_irc_colors(text):
        """Converts raw ANSI escape sequences into standard IRC color codes."""
        # Remove common Telnet negotiations if they slip through
        text = re.sub(r'\xff[\xf0-\xff][\x00-\xff]?', '', text)
        
        # Regex to catch standard ANSI escape sequences like \x1b[31m or \x1b[1;32m
        ansi_style_regex = re.compile(r'\x1b\[([0-9;]*)[mK]')
        
        def replace_color(match):
            codes = match.group(1).split(';')
            irc_format = ""
            
            if '0' in codes or not match.group(1):
                # Reset code
                irc_format += '\x0f'
            if '1' in codes:
                # Bold code
                irc_format += '\x02'
                
            for code in codes:
                if code in ANSI_TO_IRC:
                    irc_format += ANSI_TO_IRC[code]
                    
            return irc_format

        return ansi_style_regex.sub(replace_color, text)

    def mud_read_cb(data, fd):
        """Callback triggered when there is incoming data from the MUD socket."""
        global mud_sock, mud_buffer
        try:
            buffer_data = mud_sock.recv(4096)
            if not buffer_data:
                weechat.prnt(mud_buffer, "Disconnected from MUD server.")
                close_mud_connection()
                return weechat.WEECHAT_RC_OK
            
            # 1. Strip Telnet IAC sequences and reply to negotiations first
            clean_bytes = process_telnet_bytes(buffer_data, mud_sock)
            
            # 2. Decode clean text and convert ANSI to IRC colors
            decoded_text = clean_bytes.decode('latin-1', errors='ignore')
            irc_colored_text = ansi_to_irc_colors(decoded_text)
            
            # 3. Print lines out cleanly to the buffer
            for line in irc_colored_text.splitlines():
                if line.strip():
                    weechat.prnt(mud_buffer, line)
                    
        except Exception as e:
            weechat.prnt(mud_buffer, f"Error reading data: {e}")
            close_mud_connection()
            
        return weechat.WEECHAT_RC_OK

    def close_mud_connection():
        """Cleans up the socket, buffer, and WeeChat file descriptor hook."""
        global mud_sock, fd_hook, telnet_buffer
        if fd_hook:
            weechat.unhook(fd_hook)
            fd_hook = None
        if mud_sock:
            mud_sock.close()
            mud_sock = None
        telnet_buffer.clear()

    def mud_input_cb(data, buffer, input_data):
        """Callback triggered when you type a command into the WeeChat MUD buffer."""
        global mud_sock
        if mud_sock:
            try:
                # Append carriage return and newline for Telnet/MUD standards
                mud_sock.sendall((input_data + "\r\n").encode('latin-1'))
            except Exception as e:
                weechat.prnt(buffer, f"Error sending data: {e}")
        else:
            weechat.prnt(buffer, "Not connected to any MUD.")
        return weechat.WEECHAT_RC_OK

    def mud_connect_cmd(data, buffer, args):
        """The command handler for /mud_connect host port"""
        global mud_sock, fd_hook, mud_buffer
        
        split_args = args.split()
        if len(split_args) < 2:
            weechat.prnt("", "Usage: /mud_connect <host> <port>")
            return weechat.WEECHAT_RC_OK
            
        host, port = split_args[0], int(split_args[1])
        
        # Create a dedicated buffer for the MUD stream if it doesn't exist
        if not mud_buffer:
            mud_buffer = weechat.buffer_new("MUD_Client", "mud_input_cb", "", "", "")
            weechat.buffer_set(mud_buffer, "title", f"MUD Connection to {host}:{port}")
        
        close_mud_connection()
        weechat.prnt(mud_buffer, f"Connecting to {host}:{port}...")
        
        try:
            mud_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            mud_sock.connect((host, port))
            mud_sock.setblocking(False)
            
            # Hook the socket file descriptor directly into WeeChat's main event loop
            fd_hook = weechat.hook_fd(mud_sock.fileno(), 1, 0, 0, "mud_read_cb", "")
            weechat.prnt(mud_buffer, "Connected successfully!")
            weechat.buffer_set(mud_buffer, "display", "1")
        except Exception as e:
            weechat.prnt(mud_buffer, f"Connection failed: {e}")
            
        return weechat.WEECHAT_RC_OK

    # Register the custom connection slash command inside WeeChat
    weechat.hook_command("mud_connect", "Connect to a MUD directly", "<host> <port>", 
                         "Provide host and port to spawn a dedicated MUD connection buffer.", 
                         "", "mud_connect_cmd", "")
