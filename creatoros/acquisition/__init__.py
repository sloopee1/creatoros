"""Autonomous footage sourcing and recovery.

A script goes in; every beat that needs a picture gets an approved library asset, an openly licensed file from a
source that allows retrieval, or an original visual made here. If something fails later, only that beat is replaced.
CreatorOS never requests YouTube or any streaming service: those hosts are not on the list `sources` may reach.
"""
