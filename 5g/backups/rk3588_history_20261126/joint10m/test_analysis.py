"""Synthetic accounting checks; these are not board measurements."""
import unittest
from analyze_joint import direction


def start():return dict(kind='start',business_start=1000.)
def tx(seq,t,phase=0):return dict(kind='tx_data',seq=seq,sent_at=t,phase=phase,payload_bytes=1000)
def ack(seq,t,rtt,phase=0):return dict(kind='rx_ack',seq=seq,sent_at=t,received_at=t+rtt/1000,rtt_ms=((t+rtt/1000)-t)*1000,phase=phase)
def rx(seq,t=5000.,duplicate=False,reordered=False):return dict(kind='rx_data',seq=seq,t=t,duplicate=duplicate,reordered=reordered)


class AccountingTests(unittest.TestCase):
    def test_forward_and_return_confirmation_are_distinct(self):
        sender=[start(),tx(0,1000.),tx(1,1000.1),ack(0,1000.,30)]
        receiver=[rx(0),rx(1)]
        totals,_,_=direction(sender,receiver)
        self.assertEqual(totals['forward_loss'],0)
        self.assertEqual(totals['ack_unconfirmed'],1)

    def test_duplicate_does_not_inflate_delivery_and_loss(self):
        sender=[start(),tx(0,1000.),tx(1,1000.1),tx(2,1000.2),ack(0,1000.,30),ack(2,1000.2,40)]
        totals,_,_=direction(sender,[rx(0),rx(2,reordered=True),rx(2,duplicate=True)])
        self.assertEqual(totals['peer_delivered'],2)
        self.assertEqual(totals['forward_loss'],1)
        self.assertEqual(totals['duplicate_received'],1)
        self.assertEqual(totals['reordered_received'],1)

    def test_phase_uses_sender_sequence_and_independent_peer_clock(self):
        sender=[start(),tx(7,1150.01,1),ack(7,1150.01,30,1)]
        totals,stages,_=direction(sender,[rx(7,t=999999.)])
        self.assertEqual(totals['forward_loss'],0)
        self.assertEqual(stages[0]['delivered'],0)
        self.assertEqual(stages[1]['delivered'],1)

    def test_inconsistent_rtt_is_rejected(self):
        bad=ack(0,1000.,30);bad['rtt_ms']=3
        with self.assertRaises(ValueError):direction([start(),tx(0,1000.),bad],[rx(0)])


if __name__=='__main__':unittest.main()
