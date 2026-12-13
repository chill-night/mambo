import discord
from discord.ext import commands
import logging
from pathlib import Path
import sqlite3

from src.utils.config import Config
from .tasks import start_bigclock_scheduler

class MamboBot(commands.Bot):
    """
    Custom Discord bot client

    Build flow:
        - setup_hook
        - load_commands
        - on_ready
    """
    def __init__(self, command_prefix="!"):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        intents.members = True
        intents.voice_states = True
        self.mambo_data = self._setup_mambo_data()
        self.logger = self._setup_logger()
        self.mambo_db = self._initialize_mambo_db()

        super().__init__(
            command_prefix=Config.COMMAND_PREFIX,
            intents=intents
        )

    def _setup_mambo_data(self):
        """Setup Mambo Data for persistent storage"""
        Config.MAMBO_DATA_PATH.mkdir(parents=True, exist_ok=True)

    def _setup_logger(self):
        """Setup bot-specific logger"""
        Config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger("discord_logger")
        logger.setLevel(Config.LOGGING_LEVEL)
        logger.propagate = False

        # Remove any existing handlers to avoid duplicates
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)

        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )

        # File handler
        file_handler = logging.FileHandler(
            filename=Config.DISCORD_LOG_PATH,
            encoding="utf-8",
            mode="w"
        )
        file_handler.setLevel(Config.LOGGING_LEVEL)
        file_handler.setFormatter(formatter)

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(Config.LOGGING_LEVEL)
        console_handler.setFormatter(formatter)

        # Add both handlers
        logger.addHandler(file_handler)
        logger.addHandler(console_handler)

        return logger

    def _initialize_mambo_db(self):
        self.mambo_db_file = Path(f"{Config.MAMBO_DATA_PATH}/database/mambo_app.db").expanduser().resolve()
        mambo_db_path_parent = self.mambo_db_file.parent

        try:
            mambo_db_path_parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            runtimeerr_msg = f"Unable to create database directory: {mambo_db_path_parent}"
            self.logger.error(runtimeerr_msg)
            raise RuntimeError(runtimeerr_msg) from e

        database_exists = self.mambo_db_file.exists()

        try:
            conn = sqlite3.connect(self.mambo_db_file)
        except sqlite3.Error as e:
            runtimeerr_msg = f"Unable to open SQLite database: {mambo_db_path_parent}"
            self.logger.error(runtimeerr_msg)
            raise RuntimeError(runtimeerr_msg) from e

        if database_exists:
            # Verify it is actually a SQLite database
            try:
                conn.execute("PRAGMA schema_version;")
            except sqlite3.DatabaseError as e:
                runtimeerr_msg = f"{self.mambo_db_file} exists but is not a valid SQLite database. env: {Config.MAMBO_DATA_PATH}"
                conn.close()
                self.logger.error(runtimeerr_msg)
                raise RuntimeError(runtimeerr_msg) from e

            self.logger.info("Existing database opened.")
            return conn

        # New database, initialize schema
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS big_clock (
                guild_id    INTEGER PRIMARY KEY,
                channel_id  INTEGER NOT NULL,
                audio       TEXT NOT NULL,
                audio_path  TEXT NOT NULL,
                seconds     INTEGER NOT NULL,
                enable      INTEGER NOT NULL
            );

            CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
        """)

        conn.commit()

        self.logger.info(f"New database created and initialized at {Config.MAMBO_DATA_PATH}")
        return conn

    def db_set_big_clock(
        self,
        guild_id: int,
        channel_id: int,
        audio: str,
        audio_path: str,
        seconds: int,
        enable: bool,
    ):
        self.mambo_db.execute(
            """
            INSERT INTO big_clock (
                guild_id,
                channel_id,
                audio,
                audio_path,
                seconds,
                enable
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id)
            DO UPDATE SET
                channel_id=excluded.channel_id,
                audio=excluded.audio,
                audio_path=excluded.audio_path,
                seconds=excluded.seconds,
                enable=excluded.enable
            """,
            (
                guild_id,
                channel_id,
                audio,
                audio_path,
                seconds,
                int(enable),
            ),
        )
        self.mambo_db.commit()

    def db_get_all_big_clocks(self):
        cursor = self.mambo_db.execute(
            """
            SELECT
                guild_id,
                channel_id,
                audio,
                audio_path,
                seconds,
                enable
            FROM big_clock
            """
        )

        result = {}

        for row in cursor.fetchall():
            result[row[0]] = {
                "channel_id": row[1],
                "audio": row[2],
                "audio_path": row[3],
                "seconds": row[4],
                "enable": bool(row[5]),
            }

        return result

    def db_get_big_clock(self, guild_id: int):
        cursor = self.mambo_db.execute(
        """
            SELECT
                channel_id,
                audio,
                audio_path,
                seconds,
                enable
            FROM big_clock
            WHERE guild_id=?
            """,
            (guild_id,),
        )

        row = cursor.fetchone()

        if row is None:
            return None

        return {
            "channel_id": row[0],
            "audio": row[1],
            "audio_path": row[2],
            "seconds": row[3],
            "enable": bool(row[4]),
        }

    async def setup_hook(self):
        """Called when the bot is starting up"""
        self.logger.info(f'🟡 {self.user} Bot starting')
        self.logger.info("Command tree sync start")
        # Load commands/cogs here
        await self.load_commands()

        # Sync slash commands
        await self.tree.sync()

        # Start periodic big clock scheduler (idempotent helper).
        start_bigclock_scheduler(self)
        self.logger.info("Command tree sync done")

    async def load_commands(self):
        """Load all command modules"""
        extensions = [
            'src.bot.commands',
            'src.bot.handlers',
            'src.bot.purge',
            # Add more as needed from project root E.g. 'src.'
        ]

        for extension in extensions:
            try:
                self.logger.info(f"Loading extension: {extension}")
                await self.load_extension(extension)
                self.logger.info(f"Successfully loaded {extension}")
            except Exception as e:
                self.logger.error(f"Failed to load {extension}: {e}", exc_info=True)
                raise

    async def on_ready(self):
        """Called when bot is ready"""
        self.logger.info(f'🟡 {self.user} Bot connected to Discord!')
        self.logger.debug(f'Bot is in {len(self.guilds)} guilds')
        for guild in self.guilds:
            self.logger.debug(f'Guild: {guild.name} (ID: {guild.id})')
        self.logger.debug(f'Bot intents: guilds={self.intents.guilds}, members={self.intents.members}, voice_states={self.intents.voice_states}, message_content={self.intents.message_content}')
        self.logger.info(f"🟢 {self.user} Bot ready!")

    def run_bot(self):
        """Start the bot with error handling"""
        try:
            self.logger.info("Starting bot...")
            self.run(
                Config.DISCORD_TOKEN,
                log_handler=None,
                log_level=Config.LOGGING_LEVEL
            )
        except KeyboardInterrupt:
            self.logger.info("Bot stopped manually (Ctrl+C)")
        except discord.LoginFailure:
            self.logger.critical("Invalid Discord token! Check your .env file")
        except discord.HTTPException as e:
            self.logger.error(f"HTTP error occurred: {e}", exc_info=True)
        except Exception as e:
            self.logger.critical(f"Unexpected error occurred: {e}", exc_info=True)
        finally:
            self.logger.info("Bot shutdown complete")

def main():
    print("This is bot client")

if __name__ == "__main__":
    main()