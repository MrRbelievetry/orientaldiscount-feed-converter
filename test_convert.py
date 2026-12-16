import datetime as dt
import unittest
from convert import convert, COUNTRIES, variant_options, active_sale, parse_rows
NOW=dt.datetime(2026,12,16,tzinfo=dt.timezone.utc)
def row(**overrides):
    r=dict(id="A",title="Jupe de danse",description="<p>Jupe satin</p>",link="https://www.orientaldiscount.net/jupe.html",image_link="https://www.orientaldiscount.net/jupe.webp",images=[],availability="in stock",price="19.90 EUR",product_type="Costume Danse Orientale",identifier_exists="FALSE")
    r.update(overrides)
    return r
class TestConversion(unittest.TestCase):
    def test_generic_and_geo(self):
        out,report,held=convert([row()],{},COUNTRIES,NOW)
        self.assertEqual(len(out),1); self.assertEqual(out[0]["brand"],"Sans marque")
        self.assertEqual(out[0]["description"],"Jupe satin")
        self.assertEqual(len(out[0]["target_countries"]),29)
        self.assertFalse(out[0]["is_ads_eligible"])
    def test_branded(self):
        out,_,_=convert([row(title="Cône henné Neha",product_type="Henné & Tatoo")],{},COUNTRIES,NOW)
        self.assertEqual(out[0]["brand"],"Neha")
    def test_hold_unknown_brand(self):
        out,_,held=convert([row(title="Parfum femme",product_type="Qamis > Beauté orientale")],{},COUNTRIES,NOW)
        self.assertFalse(out); self.assertEqual(held[0]["reason"],"brand requires review")
    def test_variants(self):
        a=row(id="A1",item_group_id="A",link="https://www.orientaldiscount.net/jupe.html#/12-taille-s",size="S")
        b=row(id="A2",item_group_id="A",link="https://www.orientaldiscount.net/jupe.html#/13-taille-m",size="M")
        out,_,_=convert([a,b],{},COUNTRIES,NOW)
        self.assertEqual(out[0]["variant_dict"],{"Taille":"S"})
        self.assertEqual(out[1]["group_id"],"A")
    def test_pack_and_zero(self):
        out,_,held=convert([row(id="P",link="https://www.orientaldiscount.net/jupe.html#/12-ap5_pack-hidden"),row(id="Z",price="0 EUR")],{},COUNTRIES,NOW)
        self.assertFalse(out); self.assertEqual(len(held),2)
    def test_sale_expired(self):
        self.assertIsNone(active_sale(row(sale_price="10 EUR",sale_price_effective_date="2025-01-01T00:00:00Z/2025-01-02T00:00:00Z"),NOW))
if __name__=="__main__": unittest.main()
