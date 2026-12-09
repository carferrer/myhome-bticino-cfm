""" This module handles TCP connections to the OpenWebNet gateway """

import asyncio
import hmac
import hashlib
import secrets
import logging
from typing import Union
from urllib.parse import urlparse

from .discovery import find_gateways, get_gateway, get_port
from .message import OWNMessage, OWNSignaling


class OWNCommandNotSent(ConnectionError):
    """The connection was unusable before writing any byte of this command."""


class OWNGateway:
    def __init__(self, discovery_info: dict):
        # Attributes potentially provided by user
        self.address = (
            discovery_info["address"] if "address" in discovery_info else None
        )
        self._password = (
            discovery_info["password"] if "password" in discovery_info else None
        )
        # Attributes retrieved from SSDP discovery
        self.ssdp_location = (
            discovery_info["ssdp_location"]
            if "ssdp_location" in discovery_info
            else None
        )
        self.ssdp_st = (
            discovery_info["ssdp_st"] if "ssdp_st" in discovery_info else None
        )
        # Attributes retrieved from UPnP device description
        self.device_type = (
            discovery_info["deviceType"] if "deviceType" in discovery_info else None
        )
        self.friendly_name = (
            discovery_info["friendlyName"] if "friendlyName" in discovery_info else None
        )
        self.manufacturer = (
            discovery_info["manufacturer"]
            if "manufacturer" in discovery_info
            else "BTicino S.p.A."
        )
        self.manufacturer_url = (
            discovery_info["manufacturerURL"]
            if "manufacturerURL" in discovery_info
            else None
        )
        self.model_name = (
            discovery_info["modelName"]
            if "modelName" in discovery_info
            else "Unknown model"
        )
        self.model_number = (
            discovery_info["modelNumber"] if "modelNumber" in discovery_info else None
        )
        # self.presentationURL = (
        #     discovery_info["presentationURL"]
        #     if "presentationURL" in discovery_info
        #     else None
        # )
        self.serial_number = (
            discovery_info["serialNumber"] if "serialNumber" in discovery_info else None
        )
        self.udn = discovery_info["UDN"] if "UDN" in discovery_info else None
        # Attributes retrieved from SOAP service control
        self.port = discovery_info["port"] if "port" in discovery_info else None

        self._log_id = f"[{self.model_name} gateway - {self.host}]"

    @property
    def unique_id(self) -> str:
        return self.serial_number

    @unique_id.setter
    def unique_id(self, unique_id: str) -> None:
        self.serial_number = unique_id

    @property
    def host(self) -> str:
        return self.address

    @host.setter
    def host(self, host: str) -> None:
        self.address = host

    @property
    def firmware(self) -> str:
        return self.model_number

    @firmware.setter
    def firmware(self, firmware: str) -> None:
        self.model_number = firmware

    @property
    def serial(self) -> str:
        return self.serial_number

    @serial.setter
    def serial(self, serial: str) -> None:
        self.serial_number = serial

    @property
    def password(self) -> str:
        return self._password

    @password.setter
    def password(self, password: str) -> None:
        self._password = password

    @property
    def log_id(self) -> str:
        return self._log_id

    @log_id.setter
    def log_id(self, id: str) -> None:
        self._log_id = id

    @classmethod
    async def get_first_available_gateway(cls, password: str = None):
        local_gateways = await find_gateways()
        if not local_gateways:
            raise ConnectionError("No OpenWebNet gateway found")
        local_gateways[0] = {**local_gateways[0], "password": password}
        return cls(local_gateways[0])

    @classmethod
    async def find_from_address(cls, address: str):
        if address is not None:
            info = await get_gateway(address)
            if info is None:
                raise ConnectionError("OpenWebNet gateway not found at the requested address")
            return cls(info)
        else:
            return await cls.get_first_available_gateway()

    @classmethod
    async def build_from_discovery_info(cls, discovery_info: dict):
        discovery_info = dict(discovery_info)
        if (
            ("address" not in discovery_info or discovery_info["address"] is None)
            and "ssdp_location" in discovery_info
            and discovery_info["ssdp_location"] is not None
        ):
            discovery_info["address"] = urlparse(
                discovery_info["ssdp_location"]
            ).hostname

        if discovery_info.get("port") is None:
            if (
                "ssdp_location" in discovery_info
                and discovery_info["ssdp_location"] is not None
            ):
                discovery_info["port"] = await get_port(discovery_info["ssdp_location"])
            elif "address" in discovery_info and discovery_info["address"] is not None:
                found = await get_gateway(discovery_info["address"])
                if found is None:
                    raise ConnectionError("OpenWebNet gateway not found")
                return cls({**found, **{key: value for key, value in discovery_info.items() if value is not None}})
            else:
                return await cls.get_first_available_gateway(
                    password=discovery_info["password"]
                    if "password" in discovery_info
                    else None
                )

        return cls(discovery_info)


class OWNSession:
    """Connection to OpenWebNet gateway"""

    SEPARATOR = "##".encode()

    def __init__(
        self,
        gateway: OWNGateway = None,
        connection_type: str = "test",
        logger: logging.Logger = None,
    ):
        """Initialize the class
        Arguments:
        gateway: OpenWebNet gateway instance
        connection_type: used when logging to identify this session
        logger: instance of logging
        """

        self._gateway = gateway
        self._type = connection_type.lower()
        self._logger = logger if logger is not None else logging.getLogger(__name__)

        # annotations for stream reader/writer:
        self._stream_reader: asyncio.StreamReader
        self._stream_writer: asyncio.StreamWriter
        # init them to None:
        self._stream_reader = None
        self._stream_writer = None

    @property
    def gateway(self) -> OWNGateway:
        return self._gateway

    @gateway.setter
    def gateway(self, gateway: OWNGateway) -> None:
        self._gateway = gateway

    # password is a property inside OWNGateway... right?
    #@property
    #def password(self) -> str:
    #    return str(self._password)
    #@password.setter
    #def password(self, password: str) -> None:
    #    self._password = password

    @property
    def logger(self) -> logging.Logger:
        return self._logger

    @logger.setter
    def logger(self, logger: logging.Logger) -> None:
        self._logger = logger

    @property
    def connection_type(self) -> str:
        return self._type

    @connection_type.setter
    def connection_type(self, connection_type: str) -> None:
        self._type = connection_type.lower()

    @classmethod
    async def test_gateway(cls, gateway: OWNGateway) -> dict:
        connection = cls(gateway)
        return await connection.test_connection()

    async def test_connection(self) -> dict:
        """Probe one bounded session; the caller owns retries and reauthentication."""
        try:
            return await self.connect()
        finally:
            await self.close()

    async def connect(self):
        """Open and negotiate one session; never leave a failed socket behind."""
        await self.close()
        connected = False
        try:
            if self._gateway is None or not self._gateway.address:
                raise ConnectionError("A gateway address is required")
            port = int(self._gateway.port)
            if not 1 <= port <= 65535:
                raise ValueError("Invalid gateway port")
            async with asyncio.timeout(10):
                self._stream_reader, self._stream_writer = await asyncio.open_connection(
                    self._gateway.address, port, limit=4096
                )
                result = await self._negotiate()
            connected = isinstance(result, dict) and result.get("Success") is True
            return result if isinstance(result, dict) else {
                "Success": False, "Message": "cannot_connect"
            }
        except (ValueError, TypeError, UnicodeError, IndexError) as err:
            raise ConnectionError("Invalid OpenWebNet handshake") from err
        finally:
            if not connected:
                await self.close()

    async def close(self) -> None:
        """Clear stale streams and bound the wait for socket closure."""
        writer = self._stream_writer
        self._stream_reader = None
        self._stream_writer = None
        if writer is not None:
            writer.close()
            try:
                async with asyncio.timeout(5):
                    await writer.wait_closed()
            except (OSError, TimeoutError):
                self._logger.debug("Socket did not close cleanly")

    async def _read_frame(self) -> bytes:
        """Treat oversized frames as a broken connection, not a stuck buffer."""
        if self._stream_reader is None:
            raise ConnectionError("Session is not connected")
        try:
            return await self._stream_reader.readuntil(self.SEPARATOR)
        except asyncio.LimitOverrunError as err:
            raise ConnectionError("OpenWebNet frame exceeds stream limit") from err

    async def _write_frame(self, frame: str) -> None:
        self._stream_writer.write(frame.encode("ascii"))
        await self._stream_writer.drain()

    async def _read_signal(self):
        return OWNSignaling((await self._read_frame()).decode("ascii"))

    async def _negotiate(self) -> dict:
        """Accept only the documented greeting, challenge and confirmation sequence."""
        failure = {"Success": False, "Message": "cannot_connect"}
        greeting = await self._read_signal()
        if not greeting.is_ack():
            return failure
        await self._write_frame(f"*99*{0 if self._type == 'command' else 1}##")
        challenge = await self._read_signal()
        if challenge.is_ack():
            return {"Success": True, "Message": None}
        if not (challenge.is_nonce() or challenge.is_sha()):
            await self._write_frame("*#*0##")
            return failure
        if self._gateway.password is None:
            await self._write_frame("*#*0##")
            return {"Success": False, "Message": "password_required"}
        password = str(self._gateway.password)
        if challenge.is_nonce():
            try:
                encoded = self._get_own_password(password, challenge.nonce)
            except ValueError:
                return {"Success": False, "Message": "password_error"}
            await self._write_frame(f"*#{encoded}##")
            response = await self._read_signal()
            return {"Success": response.is_ack(), "Message": None if response.is_ack() else "password_error"}

        # Legrand HMAC specification: a SHA digest of the ASCII hex strings,
        # not Python's hmac construction. Each hex nibble is sent as two digits.
        method = "sha1" if challenge.is_sha_1() else "sha256"
        await self._write_frame("*#*1##")
        nonce = await self._read_signal()
        expected_length = hashlib.new(method).digest_size * 4
        if not nonce.is_nonce() or len(nonce.nonce) != expected_length:
            return failure
        self._int_string_to_hex_string(nonce.nonce)  # Validate each encoded nibble.
        nonce_b = self._hex_string_to_int_string(secrets.token_hex(expected_length // 4))
        encoded = self._encode_hmac_password(method, password, nonce.nonce, nonce_b)
        await self._write_frame(f"*#{nonce_b}*{encoded}##")
        response = await self._read_signal()
        expected = self._decode_hmac_response(method, password, nonce.nonce, nonce_b)
        valid = response.is_nonce() and hmac.compare_digest(response.nonce, expected)
        await self._write_frame("*#*1##" if valid else "*#*0##")
        return {"Success": valid, "Message": None if valid else "password_error"}

    def _get_own_password(self, password, nonce, test=False):
        start = True
        num1 = 0
        num2 = 0
        password = int(password)
        if not 0 <= password <= 0xFFFFFFFF or not nonce or not nonce.isascii() or not nonce.isdigit():
            raise ValueError("Invalid legacy password or nonce")
        for character in nonce:
            if character != "0":
                if start:
                    num2 = password
                start = False
            if character == "1":
                num1 = (num2 & 0xFFFFFF80) >> 7
                num2 = num2 << 25
            elif character == "2":
                num1 = (num2 & 0xFFFFFFF0) >> 4
                num2 = num2 << 28
            elif character == "3":
                num1 = (num2 & 0xFFFFFFF8) >> 3
                num2 = num2 << 29
            elif character == "4":
                num1 = num2 << 1
                num2 = num2 >> 31
            elif character == "5":
                num1 = num2 << 5
                num2 = num2 >> 27
            elif character == "6":
                num1 = num2 << 12
                num2 = num2 >> 20
            elif character == "7":
                num1 = (
                    num2 & 0x0000FF00
                    | ((num2 & 0x000000FF) << 24)
                    | ((num2 & 0x00FF0000) >> 16)
                )
                num2 = (num2 & 0xFF000000) >> 8
            elif character == "8":
                num1 = (num2 & 0x0000FFFF) << 16 | (num2 >> 24)
                num2 = (num2 & 0x00FF0000) >> 8
            elif character == "9":
                num1 = ~num2
            else:
                num1 = num2

            num1 &= 0xFFFFFFFF
            num2 &= 0xFFFFFFFF
            if character not in "09":
                num1 |= num2
            num2 = num1
        return num1

    def _encode_hmac_password(
        self, method: str, password: str, nonce_a: str, nonce_b: str
    ):
        if method == "sha1":
            message = (
                self._int_string_to_hex_string(nonce_a)
                + self._int_string_to_hex_string(nonce_b)
                + "736F70653E"
                + "636F70653E"
                + hashlib.sha1(password.encode()).hexdigest()
            )
            return self._hex_string_to_int_string(
                hashlib.sha1(message.encode()).hexdigest()
            )
        elif method == "sha256":
            message = (
                self._int_string_to_hex_string(nonce_a)
                + self._int_string_to_hex_string(nonce_b)
                + "736F70653E"
                + "636F70653E"
                + hashlib.sha256(password.encode()).hexdigest()
            )
            return self._hex_string_to_int_string(
                hashlib.sha256(message.encode()).hexdigest()
            )
        else:
            return None

    def _decode_hmac_response(
        self, method: str, password: str, nonce_a: str, nonce_b: str
    ):
        if method == "sha1":
            message = (
                self._int_string_to_hex_string(nonce_a)
                + self._int_string_to_hex_string(nonce_b)
                + hashlib.sha1(password.encode()).hexdigest()
            )
            return self._hex_string_to_int_string(
                hashlib.sha1(message.encode()).hexdigest()
            )
        elif method == "sha256":
            message = (
                self._int_string_to_hex_string(nonce_a)
                + self._int_string_to_hex_string(nonce_b)
                + hashlib.sha256(password.encode()).hexdigest()
            )
            return self._hex_string_to_int_string(
                hashlib.sha256(message.encode()).hexdigest()
            )
        else:
            return None

    def _int_string_to_hex_string(self, int_string: str) -> str:
        if not int_string or len(int_string) % 2 or not int_string.isascii() or not int_string.isdigit():
            raise ValueError("Invalid encoded hexadecimal string")
        if any(int(int_string[i:i+2]) > 15 for i in range(0, len(int_string), 2)):
            raise ValueError("Invalid encoded hexadecimal digit")
        hex_string = ""
        for i in range(0, len(int_string), 2):
            hex_string += f"{int(int_string[i:i+2]):x}"
        return hex_string

    def _hex_string_to_int_string(self, hex_string: str) -> str:
        int_string = ""
        for i in range(0, len(hex_string), 1):
            int_string += f"{int(hex_string[i:i+1], 16):0>2d}"
        return int_string


class OWNEventSession(OWNSession):
    def __init__(self, gateway: OWNGateway = None, logger: logging.Logger = None):
        super().__init__(gateway=gateway, connection_type="event", logger=logger)

    @classmethod
    async def connect_to_gateway(cls, gateway: OWNGateway):
        connection = cls(gateway)
        result = await connection.connect()
        if not result.get("Success"):
            await connection.close()
            raise ConnectionError("Could not establish event session")
        return connection

    async def get_next(self) -> Union[OWNMessage, str]:
        """Read a frame; transport failures are handled by the integration."""
        if self._stream_reader is None:
            raise ConnectionError("Event session is not connected")
        data = await self._read_frame()
        decoded = data.decode(errors="replace")
        try:
            message = OWNMessage.parse(decoded)
        except (ValueError, IndexError, AttributeError):
            self._logger.warning("Ignoring malformed OpenWebNet frame: %s", decoded)
            return decoded
        return message if message else decoded


class OWNCommandSession(OWNSession):
    def __init__(self, gateway: OWNGateway = None, logger: logging.Logger = None):
        super().__init__(gateway=gateway, connection_type="command", logger=logger)
        self._command_lock = asyncio.Lock()

    @classmethod
    async def send_to_gateway(cls, message: str, gateway: OWNGateway):
        connection = await cls.connect_to_gateway(gateway)
        try:
            return await connection.send(message)
        finally:
            await connection.close()

    @classmethod
    async def connect_to_gateway(cls, gateway: OWNGateway):
        connection = cls(gateway)
        result = await connection.connect()
        if not result.get("Success"):
            await connection.close()
            raise ConnectionError("Could not establish command session")
        return connection

    async def send(self, message, is_status_request: bool = False):
        """Serialize complete request/response exchanges and discard failed streams."""
        if not OWNMessage(str(message)).is_valid:
            raise ValueError("Expected one valid OpenWebNet command")
        async with self._command_lock:
            try:
                # Check after acquiring the lock: a preceding command or an idle
                # peer may have closed the stream while this sender was waiting.
                # There is no await between this check and the first write.
                if (
                    self._stream_reader is None
                    or self._stream_writer is None
                    or self._stream_reader.at_eof()
                    or self._stream_reader.exception() is not None
                    or self._stream_writer.is_closing()
                ):
                    raise OWNCommandNotSent("Command connection closed before write")
                return await self._send(message, is_status_request)
            except (OSError, EOFError, ValueError, UnicodeError, asyncio.CancelledError):
                await self.close()
                raise

    async def _send(self, message, is_status_request: bool = False):
        """Bound ACK waits and NACK retries; never replay an unacknowledged write."""
        if self._stream_writer is None or self._stream_reader is None:
            raise ConnectionError("Command session is not connected")
        for attempt in range(3):
            async with asyncio.timeout(10):
                self._stream_writer.write(str(message).encode())
                await self._stream_writer.drain()
                while True:
                    raw = await self._read_frame()
                    response = OWNMessage.parse(raw.decode())
                    if isinstance(response, OWNSignaling):
                        break
            if response.is_ack():
                log = self._logger.debug if is_status_request else self._logger.info
                log("%s Message `%s` was successfully sent.", self._gateway.log_id, message)
                return True
            if not response.is_nack():
                raise ConnectionError("Unexpected OpenWebNet acknowledgement")
            if attempt < 2:
                await asyncio.sleep(0.1)
        self._logger.error("%s Gateway rejected message `%s` after 3 attempts", self._gateway.log_id, message)
        return False
