"""colscan - 零依赖的列式查询引擎（教学 / 原型）。"""
from .store import Column, ColumnStore
from .encoding import dict_encode, dict_decode, rle_encode, rle_decode

__version__ = '0.1.0'
__all__ = ['Column', 'ColumnStore', 'dict_encode', 'dict_decode', 'rle_encode', 'rle_decode']
