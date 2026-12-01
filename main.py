from modules.utils.logger import setup_logging, get_logger, get_ws_handler
from modules.utils.ws import set_socketio
from modules.utils.layout import prepare_data
from bot import BotManager
from app import socketio, set_bot_manager, run_server


def main():
    setup_logging()
    logger = get_logger('main')
    logger.info('Initializing')

    prepare_data()

    set_socketio(socketio)
    get_ws_handler().set_socketio(socketio)

    bot_manager = BotManager()
    bot_manager.boot()
    set_bot_manager(bot_manager)

    try:
        run_server(host='127.0.0.1', port=2010)
    except KeyboardInterrupt:
        logger.info('Shutting down')
    except Exception:
        logger.exception('Server error')
    finally:
        bot_manager.shutdown()


if __name__ == '__main__':
    main()
