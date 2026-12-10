# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

import inkex

# On every traced path: the clicked points and settings, as JSON, so the tool can reopen it
TRACE_DATA = inkex.addNS('digitize_trace', 'inkstitch')
# On the group holding traced paths: the id of the picture they were traced from
TRACE_GROUP = inkex.addNS('digitize_trace_image', 'inkstitch')
