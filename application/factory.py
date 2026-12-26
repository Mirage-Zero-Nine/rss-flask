import logging

from flask import Flask


def create_app():
    from application.routes import register_routes

    flask_app = Flask(__name__)
    flask_app.logger.setLevel(logging.DEBUG)
    register_routes(flask_app)
    return flask_app
