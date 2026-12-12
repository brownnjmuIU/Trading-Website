"""Gamified condition (v2): the traditional platform plus points, badges and a leaderboard.
All logic lives in platform_core.py; the gamification rules are in gamification.py."""
import os

from platform_core import create_app

app = create_app('gamified')

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=int(os.environ.get('PORT', 5000)))
