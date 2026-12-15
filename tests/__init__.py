import faulthandler

from cloud_agent import service

service.RETRY_WAIT = 0  # the tests need not wait for a fault to pass
# a run that stalls says where, instead of sitting silently
faulthandler.dump_traceback_later(1800, exit=True)  # the whole run: it takes about 15 minutes

# most tests have the agent delete files freely: only the approval tests, which pass their own list, are about asking
from cloud_agent import loop  # noqa: E402

loop.DEFAULTS = []
