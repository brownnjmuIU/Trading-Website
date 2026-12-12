"""Traditional condition (v2). All logic lives in platform_core.py, shared with the gamified condition."""
import os

from platform_core import create_app

app = create_app('traditional')

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=int(os.environ.get('PORT', 5001)))
