from utils.logging_config import configure_logging


configure_logging()

from application.factory import create_app

app = create_app()


if __name__ == '__main__':
    app.run()
