import logging


class OmitGoogleAuth(logging.Filter):
    def filter(self, record):
        return '/api/auth/google/' not in record.getMessage()
