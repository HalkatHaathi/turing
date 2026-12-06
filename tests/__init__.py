import faulthandler

from cloud_agent import service

service.RETRY_WAIT = 0  # the tests need not wait for a fault to pass
# a run that stalls says where, instead of sitting silently
faulthandler.dump_traceback_later(900, exit=True)
