import pytest

from reflint.parsing import parse_text
from reflint.parsing.common import find_doi

BIB = r"""
@inproceedings{vaswani2017,
  title = {Attention Is All You {Need}},
  author = {Vaswani, Ashish and Shazeer, Noam},
  booktitle = {NeurIPS},
  year = {2017},
}
@article{zhang2020,
  title = "基于深度学习的文本分类研究",
  author = {张三 and 李四},
  journal = {计算机学报},
  year = 2020,
  doi = {10.11897/SP.J.1016.2020.00001}
}
"""

TEXT = """[1] 张三, 李四. 基于深度学习的文本分类研究[J]. 计算机学报, 2020, 43(1): 1-10.
[2] A. Vaswani, N. Shazeer, "Attention is all you need," in Proc. NeurIPS, 2017.
[3] He, K., Zhang, X. (2016). Deep residual learning for image recognition. In CVPR. arXiv:1512.03385
"""


def test_bibtex():
    refs = parse_text(BIB)
    assert len(refs) == 2
    assert refs[0].title == "Attention Is All You Need"
    assert refs[0].authors == ["Vaswani, Ashish", "Shazeer, Noam"]
    assert refs[0].year == 2017
    assert refs[1].lang == "zh"
    assert refs[1].doi == "10.11897/sp.j.1016.2020.00001"


def test_plaintext_mixed():
    refs = parse_text(TEXT)
    assert len(refs) == 3
    gbt, ieee, apa = refs
    assert gbt.title == "基于深度学习的文本分类研究"
    assert gbt.authors == ["张三", "李四"]
    assert gbt.year == 2020 and gbt.lang == "zh"
    assert ieee.title == "Attention is all you need"
    assert ieee.year == 2017
    assert apa.title == "Deep residual learning for image recognition"
    assert apa.authors == ["He, K.", "Zhang, X."]
    assert apa.arxiv_id == "1512.03385"


def test_latex_bibitem():
    tex = r"""\begin{thebibliography}{9}
\bibitem{a} A. Vaswani, ``Attention is all you need,'' 2017.
\bibitem{b} K. He. Deep residual learning. CVPR, 2016.
\end{thebibliography}"""
    refs = parse_text(tex)
    assert [r.key for r in refs] == ["a", "b"]


@pytest.mark.parametrize(
    "text,doi",
    [
        ("(doi:10.1109/CVPR.2016.90)", "10.1109/cvpr.2016.90"),
        ("DOI：10.13328/j.cnki.jos.007438。", "10.13328/j.cnki.jos.007438"),
        ("https://doi.org/10.1016/S0140-6736(20)30183-5.", "10.1016/s0140-6736(20)30183-5"),
    ],
)
def test_find_doi_trims_trailing_punctuation(text, doi):
    assert find_doi(text) == doi
